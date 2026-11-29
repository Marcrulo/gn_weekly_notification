"""Build AI-fred's weekly newsletter and mail it to everyone in recipients.txt.

Preview (sends nothing):
    python notify.py --dry-run
    python notify.py --html-out preview.html

Send a test to yourself only (does not touch history.json):
    python notify.py --to you@example.com

Send to the list (SMTP_PASSWORD is the only thing not in this repo):
    python notify.py

Review before sending (what the approval workflow does):
    python notify.py --save-draft draft.pickle --to you@example.com   # preview
    python notify.py --from-draft draft.pickle                        # the approved send
The second step sends exactly the issue that was previewed: nothing is
fetched or written again.
"""

from __future__ import annotations

import argparse
import getpass
import html as html_lib
import os
import pickle
import re
import smtplib
import sys
from email.message import EmailMessage
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from email.utils import formataddr, parseaddr
from pathlib import Path

import newsletter
import sources

# --- Configuration ---------------------------------------------------------
# Everything here is safe to keep in the repo. The password is not: it comes
# from the SMTP_PASSWORD environment variable (a GitHub Actions secret).
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587  # 587 = STARTTLS, 465 = implicit TLS
SMTP_USER = "mpautomation123@gmail.com"
MAIL_FROM = SMTP_USER  # Gmail rewrites From to the authenticated account anyway

# One person per line; '#' starts a comment. Edit this file to change the list.
RECIPIENTS_FILE = Path(__file__).resolve().parent / "recipients.txt"

# A review round (draft, reject, redraft ...) ends at the first Tuesday 00:00
# Copenhagen time after it started: a Sunday round runs all Sunday and Monday.
# After that nothing is sent and no new draft is made.
COPENHAGEN = ZoneInfo("Europe/Copenhagen")

# ---------------------------------------------------------------------------


def check_allowed(addresses: list[str], allowed: list[str] | None = None) -> None:
    """Refuse the whole send if any address is not on the mailing list.

    recipients.txt is the only list: a --to test can pick someone from it, but
    can never mail anyone outside it (a typo, a stray address).
    """
    allowed_set = {a.lower() for a in (recipients() if allowed is None else allowed)}
    blocked = [a for a in addresses if a.lower() not in allowed_set]
    if blocked:
        raise SystemExit(
            f"Refusing to send: {', '.join(blocked)} not in {RECIPIENTS_FILE.name}."
        )


def _parse_contact(entry: str) -> tuple[str, str]:
    """'Dr. Bott <a@x.dk>', 'Dr. Bott a@x.dk' or 'a@x.dk' -> (name, address)."""
    if "<" in entry:
        name, address = parseaddr(entry)
        return name.strip(), address.strip()
    words = entry.split()
    at = [i for i, word in enumerate(words) if "@" in word]
    if not at:
        return "", ""
    i = at[-1]
    return " ".join(words[:i] + words[i + 1:]).strip(), words[i]


def contacts(path: Path | str = RECIPIENTS_FILE) -> list[tuple[str, str]]:
    """Read the mailing list as (name, address) pairs.

    The name is how AI-fred addresses that person, title and all. Blank lines,
    # comments and repeated addresses are ignored.
    """
    found: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        entry = line.split("#", 1)[0].strip()
        if not entry:
            continue
        name, address = _parse_contact(entry)
        if address and address not in found:
            found[address] = name
    return [(name, address) for address, name in found.items()]


def recipients(path: Path | str = RECIPIENTS_FILE) -> list[str]:
    """Just the addresses from the mailing list."""
    return [address for _, address in contacts(path)]


def _password(user: str) -> str:
    # Gmail displays app passwords in groups of four ("abcd efgh ijkl mnop");
    # the spaces are presentation only and must not be sent.
    password = "".join(os.environ.get("SMTP_PASSWORD", "").split())
    if user and not password:
        if not sys.stdin.isatty():
            raise SystemExit("SMTP_PASSWORD is not set (add it as a GitHub Actions secret).")
        password = "".join(getpass.getpass(f"SMTP password for {user}: ").split())
    return password


def send_each(mails: list[tuple[str, str, str, str, str]],
              images: list[tuple[str, bytes, str]] = ()) -> None:
    """Send personal mails over one SMTP session.

    Each item is (name, address, subject, text, html). Every recipient gets
    their own mail addressed to them alone, so nobody sees anyone else.
    """
    host = os.environ.get("SMTP_HOST", SMTP_HOST)
    port = int(os.environ.get("SMTP_PORT", SMTP_PORT))
    user = os.environ.get("SMTP_USER", SMTP_USER)
    sender = os.environ.get("MAIL_FROM", MAIL_FROM) or user
    # Checked here, right before connecting, so no caller can get around it.
    check_allowed([address for _, address, *_ in mails])
    password = _password(user)

    server = smtplib.SMTP_SSL(host, port, timeout=30) if port == 465 else smtplib.SMTP(host, port, timeout=30)
    with server:
        if port != 465:
            server.starttls()
        if user:
            server.login(user, password)
        for name, address, subject, text, html in mails:
            mail = EmailMessage()
            mail["Subject"] = subject
            mail["From"] = formataddr((newsletter.AUTHOR, sender))
            mail["To"] = formataddr((name, address)) if name else address
            # multipart/alternative: clients that cannot render HTML show `text`.
            mail.set_content(text)
            mail.add_alternative(html, subtype="html")
            # Embedded images (the comic): attached to the HTML part, which
            # refers to each as src="cid:<id>". Nothing to load from the web.
            html_part = mail.get_body(("html",))
            for cid, data, subtype in images:
                html_part.add_related(data, "image", subtype, cid=f"<{cid}>")
            server.send_message(mail)


# --- Drafts ----------------------------------------------------------------


def round_deadline(started: date) -> datetime:
    """Tuesday 00:00 in Copenhagen after the day the round started."""
    days = (1 - started.weekday()) % 7 or 7
    return datetime.combine(started + timedelta(days=days), datetime.min.time(), COPENHAGEN)


def round_is_open(started: date, now: datetime | None = None) -> bool:
    return (now or datetime.now(COPENHAGEN)) < round_deadline(started)


def save_draft(issue: newsletter.Issue, path: Path | str) -> None:
    Path(path).write_bytes(pickle.dumps(issue))


def load_draft(path: Path | str, now: datetime | None = None) -> newsletter.Issue:
    """The issue that was previewed and approved. Only ever a file this repo's
    own workflow wrote (pickle runs code from what it loads)."""
    issue = pickle.loads(Path(path).read_bytes())
    if not round_is_open(issue.when, now):
        raise SystemExit(f"Refusing to send: the review round that started {issue.when} "
                         f"ended {round_deadline(issue.when):%A %d %B %H:%M}. Nothing was sent.")
    return issue


def preview_banner(text: str, html: str, review_url: str | None,
                   note: str = "") -> tuple[str, str]:
    """Mark a preview mail as one, with a link to where it is approved."""
    note = f" {note}" if note else ""
    where = f" Approve or reject it here: {review_url}" if review_url else ""
    text = f"[PREVIEW - not sent to the list yet.{note}{where}]\n\n{text}"
    link = (f' <a href="{html_lib.escape(review_url)}" style="color:#5b3a00;font-weight:bold;">'
            f"Approve or reject it here</a>." if review_url else "")
    banner = ('<div style="background:#ffe08a;color:#3d2a00;padding:12px 16px;'
              'font-family:Arial,sans-serif;font-size:14px;text-align:center;">'
              f"<b>PREVIEW</b> - not sent to the list yet.{html_lib.escape(note)}{link}</div>")
    html = re.sub(r"(<body[^>]*>)", lambda m: m.group(1) + banner, html, count=1)
    return text, html


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print the plain-text mail instead of sending")
    parser.add_argument("--html-out", metavar="PATH", help="write the HTML mail to a file to preview it")
    parser.add_argument(
        "--to",
        action="append",
        help="send to this address instead of recipients.txt (repeatable; for testing). "
        "Does not record anything in history.json.",
    )
    parser.add_argument("--save-draft", metavar="PATH",
                        help="also save the issue to PATH, and mark the mail as a preview "
                        "(needs --to; records nothing)")
    parser.add_argument("--from-draft", metavar="PATH",
                        help="send the issue saved with --save-draft instead of building a new one")
    parser.add_argument("--round-date", metavar="YYYY-MM-DD", type=date.fromisoformat,
                        help="the day the review round started (default: today); fixes the "
                        "week and the deadline for every redraft in the round")
    parser.add_argument("--minimal", action="store_true",
                        help="only the stock and papers, with plain words and no model "
                        "(the draft after three rejections)")
    args = parser.parse_args(argv)
    if args.save_draft and not args.to:
        parser.error("--save-draft is a preview: give --to with your own address")
    if args.save_draft and args.from_draft:
        parser.error("--save-draft and --from-draft do not go together")
    if args.from_draft and (args.minimal or args.round_date):
        parser.error("--from-draft sends the saved issue as it is")
    if args.save_draft and args.round_date and not round_is_open(args.round_date):
        raise SystemExit(f"The review round that started {args.round_date} has ended: "
                         "no new draft.")

    # --to is for testing: those addresses only, matched to a name from
    # recipients.txt where one is listed there.
    names = {address: name for name, address in contacts()}
    to = [(names.get(a, ""), a) for a in args.to] if args.to else contacts()
    if not (args.dry_run or args.html_out):
        # Fail before minutes of model time, not after. send_each checks again.
        check_allowed([address for _, address in to])

    history = sources.load_history()
    if args.from_draft:
        issue = load_draft(args.from_draft)
        print(f"Sending the approved draft from {issue.when}.")
    elif args.minimal:
        issue = newsletter.minimal(history, today=args.round_date)
    else:
        issue = newsletter.gather(history, today=args.round_date)
    if args.save_draft:
        save_draft(issue, args.save_draft)
        print(f"Saved the draft to {args.save_draft}.")
    subject = newsletter.subject(issue)
    if args.save_draft:
        subject = f"[Preview] {subject}"

    preview_name = to[0][0] if to else ""
    if args.html_out:
        Path(args.html_out).write_text(newsletter.html(issue, preview_name, embedded=False),
                                       encoding="utf-8")
        print(f"Wrote {args.html_out} - open it in a browser to preview.")
        return 0

    # Printed on a real send too, so the job log shows exactly what went out.
    print(f"Subject: {subject}\n\n{newsletter.text(issue, preview_name)}")
    if args.dry_run:
        return 0

    if not to:
        print(f"{RECIPIENTS_FILE.name} has no addresses - nothing to send.", file=sys.stderr)
        return 1

    def render(name: str) -> tuple[str, str]:
        text, html = newsletter.text(issue, name), newsletter.html(issue, name)
        if args.save_draft:
            text, html = preview_banner(text, html, os.environ.get("REVIEW_URL"),
                                        os.environ.get("PREVIEW_NOTE", ""))
        return text, html

    send_each([(name, address, subject, *render(name)) for name, address in to],
              images=newsletter.images(issue))
    print(f"Sent '{subject}' to {len(to)} recipient(s).")

    # Only a send to the real list counts as "used": a --to test run must not
    # burn this week's joke, comic and papers.
    if not args.to:
        sources.save_history(newsletter.record(issue, history))
        print(f"Recorded the sent joke, papers and comic in {sources.HISTORY_FILE.name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
