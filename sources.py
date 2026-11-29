"""The newsletter's sections: the canteen menu, GN's share price, AI news, AI
tools, ML papers, a joke and an xkcd.

Every fetcher takes the set of ids already sent (from history.json) and skips
those, so nothing repeats. Each returns None rather than raising when its
source is down: the newsletter then simply leaves that section out.
"""

from __future__ import annotations

import json
import os
import random
import re
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TIMEOUT = 30
USER_AGENT = "Mozilla/5.0 (weekly-newsletter)"  # Yahoo rejects Python's default

HISTORY_FILE = Path(__file__).resolve().parent / "history.json"
HISTORY_KEYS = ("jokes", "papers", "xkcd", "news", "tools")


def _get_json(url: str, headers: dict | None = None):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.load(response)


def _get_bytes(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return response.read()


def _warn(section: str, error: Exception) -> None:
    print(f"{section}: left out ({error})", file=sys.stderr)


# --- History ---------------------------------------------------------------


def load_history(path: Path = HISTORY_FILE) -> dict[str, list]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    return {key: list(data.get(key, [])) for key in HISTORY_KEYS}


def save_history(history: dict[str, list], path: Path = HISTORY_FILE) -> None:
    Path(path).write_text(json.dumps(history, indent=2) + "\n", encoding="utf-8")


# --- Joke ------------------------------------------------------------------

JOKE_URL = (
    "https://v2.jokeapi.dev/joke/Programming?safe-mode&amount=10"
    "&blacklistFlags=nsfw,religious,political,racist,sexist,explicit"
)


@dataclass
class Joke:
    id: int
    setup: str
    delivery: str = ""  # empty for one-liners


def joke(seen: set, url: str = JOKE_URL, attempts: int = 5) -> Joke | None:
    """A safe-mode programming joke whose id is not in `seen`."""
    try:
        for _ in range(attempts):  # each call returns 10 random jokes
            data = _get_json(url)
            for item in data.get("jokes", [data]):
                if item.get("error") or not item.get("safe") or item["id"] in seen:
                    continue
                if item["type"] == "single":
                    return Joke(item["id"], item["joke"])
                return Joke(item["id"], item["setup"], item["delivery"])
        raise LookupError("no unseen joke found")
    except Exception as error:  # noqa: BLE001 - a section must never sink the mail
        _warn("Joke", error)
        return None


# --- Stocks ----------------------------------------------------------------


@dataclass(frozen=True)
class Listing:
    name: str  # how the mail names the company
    symbol: str  # Yahoo's ticker
    # Shown next to the name. Never the bare ticker: mail clients turn "GN.CO"
    # into a link to the gn.co website.
    exchange: str


# The stocks in the newsletter, in this order. To add one, add a line with
# its Yahoo ticker from finance.yahoo.com - e.g. SOON.SW is Sonova in Zurich,
# DEMANT.CO is Demant in Copenhagen.
STOCKS = (
    Listing("GN Store Nord", "GN.CO", "Nasdaq Copenhagen: GN"),
    Listing("Amplifon", "AMP.MI", "Borsa Italiana: AMP"),
)
# A month, so the close before the latest week is there even after a holiday.
STOCK_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1mo&interval=1d"


@dataclass
class Stock:
    name: str
    currency: str
    month: list[tuple[date, float]]  # every close in the last month, oldest first
    week_start: int  # index into `month` of the latest week's first trading day
    exchange: str = ""

    @property
    def week(self) -> list[tuple[date, float]]:
        """The trading days of the latest week (the one ending this Sunday)."""
        return self.month[self.week_start:]

    @property
    def previous_close(self) -> float:
        """The close just before the latest week."""
        return self.month[self.week_start - 1][1]

    @property
    def change(self) -> float:
        return self.month[-1][1] - self.previous_close

    @property
    def change_pct(self) -> float:
        return 100 * self.change / self.previous_close


def stock(listing: Listing = STOCKS[0]) -> Stock | None:
    """One stock's latest week, or None if Yahoo has nothing usable."""
    try:
        url = STOCK_URL.format(symbol=urllib.parse.quote(listing.symbol))
        result = _get_json(url)["chart"]["result"][0]
        meta = result["meta"]
        closes = [
            (datetime.fromtimestamp(ts, timezone.utc).date(), close)
            for ts, close in zip(result["timestamp"], result["indicators"]["quote"][0]["close"])
            if close is not None
        ]
        if len(closes) < 2:
            raise LookupError(f"only {len(closes)} closes returned")
        # The latest week = trading days in the same ISO week as the last close.
        last_week = closes[-1][0].isocalendar()[:2]
        start = next(i for i, (d, _) in enumerate(closes) if d.isocalendar()[:2] == last_week)
        if start == 0:
            raise LookupError("no close before the latest week to compare with")
        return Stock(
            name=listing.name,
            currency=meta.get("currency", ""),
            month=closes,
            week_start=start,
            exchange=listing.exchange,
        )
    except Exception as error:  # noqa: BLE001
        _warn(f"Stock {listing.name}", error)
        return None


def stocks(listings: tuple[Listing, ...] = STOCKS) -> list[Stock] | None:
    """Every listed stock that could be fetched; None if none could."""
    found = [s for s in map(stock, listings) if s]
    return found or None


# --- Papers ----------------------------------------------------------------

# Hugging Face is the main source: a documented public API, curated by humans
# and ranked by upvotes. alphaXiv's "hot this week" feed is the fallback for
# when Hugging Face is down; it is undocumented, so it may change without notice.
# (Papers with Code, the other obvious source, was shut down in July 2025.)
PAPERS_URL = "https://huggingface.co/api/daily_papers?week={week}&limit=100"
ALPHAXIV_URL = "https://api.alphaxiv.org/papers/v3/feed?pageNum=0&sort=Hot&pageSize=30&interval=7%20Days"
# The human-readable pages the "upvotes" line links to.
HF_WEEK_PAGE = "https://huggingface.co/papers/week/{week}"
ALPHAXIV_WEEK_PAGE = "https://www.alphaxiv.org/?sort=Hot&interval=7+Days"
ARXIV_ID = re.compile(r"^\d{4}\.\d{4,5}$")


@dataclass
class Paper:
    id: str  # arXiv id on Hugging Face, alphaXiv's paper id otherwise
    title: str
    summary: str
    upvotes: int
    url: str = ""  # the article itself: arXiv when the id is an arXiv id
    list_url: str = ""  # the source's page of this week's papers
    source: str = "Hugging Face"

    def __post_init__(self):
        self.url = self.url or f"https://arxiv.org/abs/{self.id}"


def _first_sentence(text: str) -> str:
    return re.split(r"(?<=\.)\s", text or "")[0]


def _hf_papers(seen: set, today: date) -> list[Paper]:
    # The newsletter goes out on Sunday, but GitHub's cron can start it a day or
    # two late. Use the week of the latest Sunday (today, if it is one).
    sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    year, week, _ = sunday.isocalendar()
    week = f"{year}-W{week:02d}"
    items = _get_json(PAPERS_URL.format(week=week))
    found = []
    for item in sorted(items, key=lambda i: -i["paper"].get("upvotes", 0)):
        paper = item["paper"]
        if paper["id"] in seen:
            continue
        # ai_summary is a one-liner; fall back to the abstract's first sentence.
        summary = paper.get("ai_summary") or _first_sentence(paper.get("summary", ""))
        found.append(Paper(paper["id"], _squash(paper["title"]), _squash(summary),
                           paper.get("upvotes", 0), list_url=HF_WEEK_PAGE.format(week=week)))
    return found


def _alphaxiv_papers(seen: set) -> list[Paper]:
    found = []
    for paper in _get_json(ALPHAXIV_URL)["papers"]:
        pid = paper.get("universal_paper_id") or paper["id"]
        if pid in seen:
            continue
        summary = paper.get("feed_description") or _first_sentence(paper.get("abstract", ""))
        votes = (paper.get("metrics") or {}).get("public_total_votes") or 0
        # Most alphaXiv papers carry their arXiv id; the rest only exist there.
        url = "" if ARXIV_ID.match(pid) else f"https://www.alphaxiv.org/abs/{pid}"
        found.append(Paper(pid, _squash(paper["title"]), _squash(summary), votes, url=url,
                           list_url=ALPHAXIV_WEEK_PAGE, source="alphaXiv"))
    return found


def papers(seen: set, today: date | None = None, count: int = 3) -> list[Paper] | None:
    """The week's top papers not sent before: Hugging Face, else alphaXiv."""
    for name, fetch in (("Hugging Face", lambda: _hf_papers(seen, today or date.today())),
                        ("alphaXiv", lambda: _alphaxiv_papers(seen))):
        try:
            found = fetch()[:count]
            if not found:
                raise LookupError("no unseen papers this week")
            return found
        except Exception as error:  # noqa: BLE001
            _warn(f"Papers from {name}", error)
    return None


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# --- xkcd ------------------------------------------------------------------

XKCD_CATEGORIES = ("Artificial_Intelligence", "Computers")
CATEGORY_URL = (
    "https://www.explainxkcd.com/wiki/api.php?action=query&list=categorymembers"
    "&cmtitle=Category:{name}&cmnamespace=0&cmlimit=500&format=json"
)


@dataclass
class Comic:
    num: int
    title: str
    img: str
    alt: str
    # The image itself, embedded in the mail: many clients block or fail to
    # load images from other servers. Empty if the download failed, in which
    # case the mail falls back to linking `img`.
    image: bytes = b""

    @property
    def url(self) -> str:
        return f"https://xkcd.com/{self.num}/"

    @property
    def image_subtype(self) -> str:
        """'png', 'jpeg' or 'gif', from the image's file name."""
        ext = self.img.rsplit(".", 1)[-1].lower()
        return "jpeg" if ext in ("jpg", "jpeg") else ext if ext in ("png", "gif") else "png"


def comic_numbers(categories=XKCD_CATEGORIES) -> set[int]:
    """Comic numbers in the explainxkcd categories. Pages titled '329: Turing
    Test' are comics; the rest ('unixkcd', 'Five-Minute Comics') are not."""
    numbers = set()
    for name in categories:
        url = CATEGORY_URL.format(name=name)
        cont = ""
        while True:
            data = _get_json(url + cont)
            for member in data["query"]["categorymembers"]:
                match = re.match(r"(\d+):", member["title"])
                if match:
                    numbers.add(int(match.group(1)))
            if "continue" not in data:
                break
            cont = "&cmcontinue=" + urllib.parse.quote(data["continue"]["cmcontinue"])
    return numbers


def comic(seen: set, rng: random.Random | None = None) -> Comic | None:
    try:
        candidates = sorted(comic_numbers() - set(seen))
        if not candidates:
            raise LookupError("every comic in the categories has been sent")
        num = (rng or random).choice(candidates)
        data = _get_json(f"https://xkcd.com/{num}/info.0.json")
        comic = Comic(num, data["safe_title"], data["img"], data["alt"])
        try:
            comic.image = _get_bytes(comic.img)
        except Exception as error:  # noqa: BLE001 - a linked image is still better than none
            _warn("xkcd image (linking it instead)", error)
        return comic
    except Exception as error:  # noqa: BLE001
        _warn("xkcd", error)
        return None


# --- Canteen menu ----------------------------------------------------------


def menu(today: date | None = None):
    """The coming week's canteen menu (a veggie_menu.Week), or None.

    The week starting the Monday after `today`. Coor publishes it some time on
    Sunday; until then the next-week tab is empty and the section is left out.
    """
    import veggie_menu  # here, so a test of another section never touches it

    try:
        week = veggie_menu.get_upcoming_week(today=today)
        if not any(day.dishes for day in week.days):
            raise LookupError(f"week {week.number} has no dishes yet")
        return week
    except Exception as error:  # noqa: BLE001
        _warn("Canteen menu", error)
        return None


# --- AI news and tools -----------------------------------------------------

# Hacker News, through Algolia's documented public search API: the week's
# most-upvoted stories, kept to the ones about AI or machine learning.
HN_SEARCH = "https://hn.algolia.com/api/v1/search"
HN_ITEM = "https://news.ycombinator.com/item?id={id}"
GITHUB_SEARCH = "https://api.github.com/search/repositories"
# New repos under any of these GitHub topics count as AI/ML tools. GitHub's
# search cannot OR topics, so each is its own request: keep this under 30, the
# searches a minute GitHub allows with the workflow's token. A topic that fails
# is skipped. Broad topics first; the rest catch tools the broad ones miss.
TOOL_TOPICS = (
    # broad
    "ai", "artificial-intelligence", "machine-learning", "deep-learning", "llm",
    "large-language-models", "generative-ai",
    # agents and LLM apps
    "ai-agents", "agentic-ai", "mcp", "rag", "claude-code", "ai-tools", "local-llm",
    # building and running models
    "pytorch", "transformers", "fine-tuning", "llm-inference", "mlops", "vector-database",
    # fields of ML
    "computer-vision", "nlp", "speech-recognition", "text-to-speech", "audio-processing",
    "diffusion-models", "reinforcement-learning", "robotics",
)
WEEK = timedelta(days=7)

# What makes a title "about AI or ML". Matched as whole words, any case, in the
# title only. Written to catch what is coming, not just this week: model
# families match any version (GPT-7, Claude 6, Qwen4...), and whole fields of
# ML are covered, not only LLMs. Each entry is a regex; add to whichever group
# fits. Ambiguous everyday words (attention, prompt, cursor, sonnet, whisper,
# tokens, chroma, continue) are left out on purpose, or only count in an AI
# phrase. Short acronyms that are also words (RAG, MoE) count only in
# capitals: (?-i:...).
_V = r"[\w.-]*"  # any version suffix: GPT-5.2, Llama-4-Scout, Qwen3.5-35B-A3B
AI_TERMS = {
    "general": [
        r"AI", r"AGI", r"(?-i:ASI)", r"GenAI", r"artificial (general )?intelligence",
        r"superintelligen(ce|t)", r"machine[- ]learning", r"(?-i:ML)", r"deep[- ]learning",
        r"neural( net(work)?s?)?", r"generative", r"multimodal", r"data science",
        r"(large |small |vision |frontier |foundation |reasoning |language |world |OSS |open |local "
        r"|diffusion |embedding |speech |audio |video |image |weather |protein )models?",
        r"models?('s)? (quality|capabilities|weights|training|release|card)",
        # A model size: 27B, 3.5B, 35B-A3B - but not money ($27B).
        r"(?-i:(?<![$€£.\d])\d{1,4}(\.\d+)?B(-A\d+B)?)",
        r"[LSV]LMs?", r"LLM\w*", r"(?-i:VLAs?)", r"open[- ]weights?",
        r"training (data|runs?|compute)", r"synthetic data", r"datasets?", r"scaling laws?",
        r"test[- ]time (compute|scaling|training)", r"pre-?training", r"post-?training",
        r"AI (safety|policy|act|regulation|bubble|slop|art|music|video|search|PC|chips?)",
    ],
    "labs, companies and people": [
        r"OpenAI", r"Anthropic", r"DeepMind", r"Meta AI", r"(?-i:FAIR)", r"Mistral", r"Cohere",
        r"xAI", r"Hugging ?Face", r"Perplexity", r"Stability AI", r"Midjourney", r"Runway(ML)?",
        r"Character\.ai", r"Scale AI", r"Groq", r"Cerebras", r"SambaNova", r"CoreWeave",
        r"Together AI", r"Fireworks AI", r"Replicate", r"Modal Labs", r"Lambda Labs",
        r"Zhipu", r"Z\.ai", r"Moonshot AI", r"MiniMax", r"Baichuan", r"StepFun", r"01\.AI",
        r"Safe Superintelligence", r"Thinking Machines", r"Sakana( AI)?", r"Black Forest Labs",
        r"Allen (Institute for )?AI", r"AI2", r"EleutherAI", r"Nous Research", r"LAION",
        r"Liquid AI", r"Reka AI", r"Inflection AI", r"Adept AI", r"Poolside AI", r"Magic\.dev",
        r"Physical Intelligence", r"Figure AI", r"Skild( AI)?", r"World Labs", r"ElevenLabs",
        r"Suno", r"Udio", r"Pika( Labs)?", r"Luma AI", r"Synthesia", r"Harvey AI",
        r"OpenRouter", r"Unsloth", r"Kaggle",
        r"(Dario )?Amodei", r"(Sam )?Altman", r"(Demis )?Hassabis", r"(Ilya )?Sutskever",
        r"(Andrej )?Karpathy", r"(Yann )?LeCun", r"(Geoffrey )?Hinton", r"(Yoshua )?Bengio",
        r"(Fei-Fei Li)", r"(Mustafa )?Suleyman", r"(Mira )?Murati", r"(Greg )?Brockman",
        r"(Noam )?Shazeer", r"(Jan )?Leike", r"(Chris )?Olah", r"(Simon )?Willison",
    ],
    "models and products": [
        rf"GPT{_V}", r"ChatGPT", r"Codex", r"(?-i:o[134](-(mini|pro|preview))?)",
        rf"Claude{_V}( (Code|Opus|Sonnet|Haiku|Fable)( \d{_V})?)?", rf"Gemini{_V}", rf"Gemma{_V}",
        r"Bard", r"Copilots?", rf"Llama{_V}", rf"Mixtral{_V}", rf"Qwen{_V}", rf"DeepSeek{_V}",
        rf"GLM{_V}", rf"Grok{_V}", rf"Kimi{_V}", rf"Phi-\d{_V}", r"(?-i:ERNIE)", r"Hunyuan",
        r"Doubao", rf"Nemotron{_V}", rf"Granite[- ]\d{_V}", rf"OLMo{_V}",
        rf"Command[- ]R{_V}", r"Sora", rf"Veo ?\d*", r"DALL-?E", r"Imagen", r"Stable Diffusion",
        rf"SDXL", rf"Flux[.-]\d{_V}", r"Midjourney", r"NotebookLM", r"Gemini CLI", r"Google Jules",
        r"AlphaFold", r"AlphaGo", r"AlphaZero", r"AlphaEvolve", r"AlphaProof", r"GraphCast",
        r"Segment Anything", rf"YOLO(v?\d+)?", r"Whisper\.cpp", r"faster-whisper",
        r"(Cursor|Windsurf) (AI|IDE|editor|agent)", r"Aider", r"Cline", r"Devin AI",
        r"Siri", r"Alexa", r"Apple Intelligence", r"Galaxy AI",
    ],
    "frameworks and tooling": [
        r"PyTorch", r"TensorFlow", r"JAX", r"Keras", r"scikit-learn", r"sklearn", r"XGBoost",
        r"LightGBM", r"CatBoost", r"spaCy", r"OpenCV", r"ONNX", r"TensorRT", r"OpenVINO",
        r"Core ?ML", r"MLX", r"GGUF", r"GGML", r"safetensors", r"ExLlama\w*", r"llama\.cpp",
        r"vLLM", r"SGLang", r"Ollama", r"LM Studio", r"LocalAI", r"Open WebUI", r"ComfyUI",
        r"LangChain", r"LangGraph", r"LlamaIndex", r"DSPy", r"CrewAI", r"AutoGen", r"Haystack",
        r"PEFT", r"(?-i:TRL)", r"Axolotl", r"DeepSpeed", r"Megatron", r"MLflow",
        r"Weights (&|and) Biases", r"wandb", r"(?-i:MLOps)", r"LLMOps", r"Jupyter",
        r"pgvector", r"FAISS", r"Pinecone", r"Weaviate", r"Qdrant", r"Milvus", r"LanceDB",
        r"vector (databases?|search|stores?)", r"Triton (kernels?|Inference)",
    ],
    "techniques and research": [
        r"transformers?", r"diffusion", r"flow matching", r"embeddings?", r"(?-i:RAG)",
        r"retrieval[- ]augmented", r"fine-?tun(e|es|ed|ing)", r"LoRA", r"QLoRA",
        r"quantiz(ation|ed|ing)", r"distill(ation|ed)", r"RLHF", r"(?-i:RLVR|DPO|GRPO|PPO)",
        r"reinforcement learning", r"(self-|semi-|un)?supervised learning", r"contrastive learning",
        r"transfer learning", r"federated learning", r"few-shot", r"zero-shot", r"in-context learning",
        r"inference", r"tokeni[sz](ers?|ation)", r"context (windows?|engineering)",
        r"chain[- ]of[- ]thought", r"reasoning (traces?|tokens?)", r"hallucinat\w*",
        r"(mechanistic )?interpretability", r"sparse autoencoders?", r"alignment (research|tax)",
        r"jailbreak\w*", r"prompt (injection|engineering)", r"system prompts?", r"evals?",
        r"backprop\w*", r"gradient (descent|boosting)", r"mixture[- ]of[- ]experts", r"(?-i:MoE)",
        r"state[- ]space models?", r"Mamba", r"RWKV", r"(?-i:KANs?)", r"(?-i:JEPA)",
        r"convolutional", r"(?-i:CNNs?|RNNs?|LSTMs?|GANs?|VAEs?)", r"autoencoders?",
        r"random forests?", r"decision trees?", r"recommend(er|ation) (systems?|engines?|algorithms?)",
        r"anomaly detection", r"(time[- ]series )?forecasting models?", r"Bayesian (optimi[sz]ation|inference)",
        r"world models?", r"embodied (AI|agents?)", r"sim-?to-?real",
    ],
    "fields: vision, speech, audio, language": [
        r"computer vision", r"image (recognition|classification|generation|segmentation)",
        r"object detection", r"(semantic |instance )?segmentation models?", r"facial recognition",
        r"face recognition", r"(?-i:OCR)", r"text-to-(image|video|speech|music|3D)",
        r"speech-to-(text|speech)", r"speech (recognition|synthesis|enhancement|models?)",
        r"(?-i:ASR|TTS)", r"voice (cloning|clones?|assistants?|agents?|AI)", r"deepfakes?",
        r"audio (generation|models?|separation|ML)", r"noise (suppression|cancell?ation) (AI|models?)",
        r"source separation", r"keyword spotting", r"hearing aids? (AI|with AI)",
        r"natural language processing", r"(?-i:NLP)", r"machine translation", r"sentiment analysis",
    ],
    "agents and coding": [
        r"agents?", r"agentic", r"multi-agent", r"(?-i:MCP)", r"model context protocol",
        r"(?-i:A2A)", r"computer[- ]use", r"browser agents?", r"vibe[- ]cod(e|ed|ing|ers?)",
        r"coding (agents?|assistants?|models?)", r"chatbots?", r"AI[- ](assisted|generated|written|powered)",
        r"agent (skills?|frameworks?|harness(es)?)", r"autocomplete (model|AI)",
    ],
    "benchmarks and venues": [
        r"ImageNet", r"MNIST", r"CIFAR", r"MMLU\w*", r"SWE-bench\w*", r"ARC-AGI\w*", r"HumanEval",
        r"GPQA", r"Humanity's Last Exam", r"LMArena", r"Chatbot Arena", r"Terminal-Bench",
        r"NeurIPS", r"ICML", r"ICLR", r"CVPR", r"ICCV", r"ECCV", r"EMNLP", r"Interspeech",
        r"ICASSP", r"AAAI",
    ],
}
# Signals of AI *news* but not of an AI tool: "old Nvidia tech demos" or a
# robot vacuum launch is not an AI tool, but GPU export rules are AI news.
AI_NEWS_ONLY_TERMS = [
    r"Nvidia", r"Jensen Huang", r"Lisa Su", r"GPUs?", r"TPUs?", r"NPUs?", r"LPUs?",
    rf"[HB][12]\d0s?", r"GB[23]00", r"Blackwell", r"Vera Rubin", r"MI[34]\d\d\w*",
    r"Trainium\d*", r"Inferentia\d*", r"Gaudi ?\d", r"CUDA", r"ROCm", r"HBM\d*",
    r"(AI |GPU )?data ?cent(er|re)s?", r"supercomputers?", r"exaflops?",
    r"chip export(s| controls?| rules?)", r"export controls?",
    r"robot(s|ics)?", r"humanoids?", r"self-driving", r"autonomous (cars?|vehicles?|driving|trucks?)",
    r"Waymo", r"robotaxis?", r"Tesla (FSD|Optimus)", r"FSD", r"Optimus", r"Boston Dynamics",
    r"drones? (AI|swarms?)",
]


def _terms(terms: list[str]) -> re.Pattern:
    return re.compile(rf"\b({'|'.join(terms)})\b", re.IGNORECASE)


AI_WORDS = _terms([t for group in AI_TERMS.values() for t in group])
AI_NEWS_WORDS = _terms([t for group in AI_TERMS.values() for t in group] + AI_NEWS_ONLY_TERMS)
# The mail goes to colleagues: a crude title is skipped, however popular.
CRUDE = re.compile(r"(fuck|shit|bitch|asshole|cunt|wtf|\bdamn|\bcrap\b|\bpiss|porn|\bsex\b|\bnsfw\b)",
                   re.IGNORECASE)


def is_ai(text: str, news: bool = False) -> bool:
    return bool((AI_NEWS_WORDS if news else AI_WORDS).search(text or ""))


def _gist(title: str) -> set[str]:
    """A title's longer words, cut to their first five letters."""
    return {w[:5] for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 2}


def same_story(a: str, b: str) -> bool:
    """Two titles for one event ('Nvidia reinstates Jensen Huang as CEO' and
    'Jensen Huang reinstated as Nvidia CEO'): mostly the same words."""
    x, y = _gist(a), _gist(b)
    return bool(x and y) and len(x & y) / len(x | y) >= 0.6


def is_crude(text: str) -> bool:
    return bool(CRUDE.search(text or ""))


@dataclass
class News:
    id: str  # the Hacker News item id
    title: str
    url: str  # the article; the discussion itself for text posts
    points: int
    comments: int

    @property
    def discussion(self) -> str:
        return HN_ITEM.format(id=self.id)

    @property
    def site(self) -> str:
        host = urllib.parse.urlparse(self.url).hostname or ""
        return host.removeprefix("www.")


@dataclass
class Tool:
    id: str  # "github:owner/name" or "hn:<item id>"
    name: str
    url: str
    description: str
    score: int  # stars on GitHub, points on Show HN
    source: str  # "GitHub" or "Show HN"


def _hn(tags: str, since: datetime) -> list[dict]:
    query = urllib.parse.urlencode({
        "tags": tags,
        "numericFilters": f"created_at_i>{int(since.timestamp())},points>20",
        "hitsPerPage": 1000,
    })
    hits = _get_json(f"{HN_SEARCH}?{query}")["hits"]
    return sorted(hits, key=lambda h: -(h.get("points") or 0))


def news(seen: set, now: datetime | None = None, count: int = 5) -> list[News] | None:
    """The week's top AI stories on Hacker News, not sent before."""
    try:
        since = (now or datetime.now(timezone.utc)) - WEEK
        found = []
        for hit in _hn("story", since):
            title = _squash(hit.get("title") or "")
            if hit["objectID"] in seen or not is_ai(title, news=True) or is_crude(title):
                continue
            if title.lower().startswith("show hn"):
                continue  # launches are tools, not news
            if any(same_story(title, n.title) for n in found):
                continue  # a second post of the same story, with fewer points
            found.append(News(hit["objectID"], title, hit.get("url") or HN_ITEM.format(id=hit["objectID"]),
                              hit.get("points") or 0, hit.get("num_comments") or 0))
            if len(found) == count:
                break
        if not found:
            raise LookupError("no AI stories this week")
        return found
    except Exception as error:  # noqa: BLE001
        _warn("AI news", error)
        return None


def _github_tools(seen: set, since: datetime) -> list[Tool]:
    token = os.environ.get("GITHUB_TOKEN")
    headers = {"Accept": "application/vnd.github+json",
               **({"Authorization": f"Bearer {token}"} if token else {})}
    repos, failed = {}, []
    for topic in TOOL_TOPICS:
        query = urllib.parse.urlencode({"q": f"topic:{topic} created:>={since:%Y-%m-%d}",
                                        "sort": "stars", "order": "desc", "per_page": 20})
        try:
            items = _get_json(f"{GITHUB_SEARCH}?{query}", headers=headers)["items"]
        except Exception as error:  # noqa: BLE001 - one topic is not worth the section
            failed.append(f"{topic} ({error})")
            continue
        for repo in items:
            repos[repo["full_name"]] = repo
    if failed:
        print(f"AI tools from GitHub: skipped {len(failed)} topic(s): {'; '.join(failed)[:300]}",
              file=sys.stderr)
    if len(failed) == len(TOOL_TOPICS):
        raise LookupError("every topic search failed")
    found = []
    for repo in sorted(repos.values(), key=lambda r: -r["stargazers_count"]):
        tid, text = f"github:{repo['full_name']}", f"{repo['full_name']} {repo.get('description') or ''}"
        if tid in seen or is_crude(text):
            continue
        found.append(Tool(tid, repo["full_name"], repo["html_url"],
                          _squash(repo.get("description") or ""), repo["stargazers_count"], "GitHub"))
    return found


def _show_hn_tools(seen: set, since: datetime) -> list[Tool]:
    found = []
    for hit in _hn("show_hn", since):
        title = _squash(hit.get("title") or "")
        tid = f"hn:{hit['objectID']}"
        if tid in seen or not is_ai(title) or is_crude(title):
            continue
        # "Show HN: Name - what it does" -> name "Name", description the rest.
        name, _, about = re.sub(r"^Show HN:\s*", "", title).partition(" – ")
        if not about:
            name, _, about = name.partition(" - ")
        found.append(Tool(tid, name.strip(), hit.get("url") or HN_ITEM.format(id=hit["objectID"]),
                          about.strip(), hit.get("points") or 0, "Show HN"))
    return found


def tools(seen: set, now: datetime | None = None, github: int = 3,
          show_hn: int = 2) -> list[Tool] | None:
    """New AI tools of the week: the most-starred new GitHub repos with AI
    topics, then the top AI launches on Show HN. Either source alone will do."""
    since = (now or datetime.now(timezone.utc)) - WEEK
    found = []
    for name, fetch, count in (("GitHub", _github_tools, github), ("Show HN", _show_hn_tools, show_hn)):
        try:
            found += fetch(seen, since)[:count]
        except Exception as error:  # noqa: BLE001
            _warn(f"AI tools from {name}", error)
    if not found:
        _warn("AI tools", LookupError("none found"))
        return None
    return found
