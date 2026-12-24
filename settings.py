"""
Typed application settings — the single place where *tuning / integration*
environment variables are read.

``config.py`` keeps the core identity settings (Telegram, Gemini, platform
credentials, paths, projects.json). Everything that used to be scattered as
``os.getenv`` calls across ``video_generator``, ``footage_db``, ``scraper``,
``fighter_facts``, ``github_uploader``, ``bot`` and the publishers lives here,
grouped into sections::

    from settings import settings

    settings.tts.backend
    settings.footage.min_score
    settings.smart_clips.enabled
    settings.publishing.github_media_token

``settings`` is a live proxy: every attribute access re-checks the ``.env``
mtime and rebuilds the sections when the file changed, so rotating a token in
``.env`` takes effect in the long-running ``main.py`` / ``webapp.py`` processes
without a restart. Call ``settings.reload()`` to force it.
"""
from __future__ import annotations

import os
import tempfile
import threading
from dataclasses import dataclass, field

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")

load_dotenv(ENV_PATH)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _str(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _int(name: str, default: int) -> int:
    try:
        return int(_str(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_str(name, str(default)))
    except ValueError:
        return default


def _bool(name: str, default: bool = True) -> bool:
    raw = _str(name, "1" if default else "0").lower()
    return raw not in ("0", "false", "no", "off", "")


def _list(name: str, default: list[str]) -> list[str]:
    items = [c.strip() for c in _str(name).split(",") if c.strip()]
    return items or list(default)


# ---------------------------------------------------------------------------
# sections
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TTSSettings:
    backend: str                    # "edge" (default) | "gemini"
    gemini_model: str
    gemini_fallback_model: str
    gemini_timeout_s: float
    gemini_voice_en: str
    gemini_voice_ru: str
    # Cloudflare Workers AI Whisper — word-level timings (optional)
    cf_account_id: str
    cf_api_token: str
    cf_whisper_model: str

    @classmethod
    def load(cls) -> "TTSSettings":
        return cls(
            backend=_str("TTS_BACKEND", "edge").lower(),
            gemini_model=_str("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts"),
            gemini_fallback_model=_str("GEMINI_TTS_FALLBACK_MODEL", "gemini-3.8-flash-lite-tts"),
            gemini_timeout_s=_float("GEMINI_TTS_TIMEOUT_S", 45.0),
            gemini_voice_en=_str("GEMINI_TTS_VOICE_EN", "Schedar"),
            gemini_voice_ru=_str("GEMINI_TTS_VOICE_RU", "Kore"),
            cf_account_id=_str("CLOUDFLARE_ACCOUNT_ID"),
            cf_api_token=_str("CLOUDFLARE_API_TOKEN"),
            cf_whisper_model=_str("CF_WHISPER_MODEL", "@cf/openai/whisper-large-v3-turbo"),
        )


@dataclass(frozen=True)
class VideoSettings:
    hook_card_sec: float
    footage_max_shot_sec: float
    encoder_override: str           # VIDEO_ENCODER — force a specific h264 encoder
    yt_cookies_file: str
    yt_cookies_browser: str
    vision_model: str
    frame_match_verify: bool
    footage_db_enabled: bool
    hd_filter: bool                 # VIDEO_HD_FILTER — «HD-питомец»-style colour/sharpness grade
    montage: str                    # VIDEO_MONTAGE — "hyperframes" (branded layout) | "ffmpeg" (legacy full-frame)
    hf_cli: str                     # HYPERFRAMES_CLI — npm spec run through npx (pinned for reproducible renders)
    hf_timeout_s: float             # HYPERFRAMES_TIMEOUT_S — hard limit for one render
    infographics_max: int           # VIDEO_INFOGRAPHICS_MAX — max infographic cards per video (0 = off)
    footage_zoom: float             # VIDEO_FOOTAGE_ZOOM — smooth push-in over each footage shot (0.08 = +8 % by the end; 0 = off)

    @classmethod
    def load(cls) -> "VideoSettings":
        return cls(
            hook_card_sec=_float("HOOK_CARD_SEC", 1.8),
            footage_max_shot_sec=_float("FOOTAGE_MAX_SHOT_SEC", 3.0),
            encoder_override=_str("VIDEO_ENCODER"),
            yt_cookies_file=_str("YT_COOKIES_FILE"),
            yt_cookies_browser=_str("YT_COOKIES_BROWSER", "chrome"),
            vision_model=_str("GEMINI_VISION_MODEL", "gemini-3.5-flash-lite"),
            frame_match_verify=_bool("FRAME_MATCH_VERIFY", True),
            footage_db_enabled=_str("FOOTAGE_DB_ENABLED", "1") == "1",
            hd_filter=_bool("VIDEO_HD_FILTER", True),
            montage=_str("VIDEO_MONTAGE", "hyperframes").lower(),
            hf_cli=_str("HYPERFRAMES_CLI", "hyperframes@0.10.43"),
            hf_timeout_s=_float("HYPERFRAMES_TIMEOUT_S", 900.0),
            infographics_max=max(0, _int("VIDEO_INFOGRAPHICS_MAX", 2)),
            footage_zoom=min(0.5, max(0.0, _float("VIDEO_FOOTAGE_ZOOM", 0.08))),
        )

    @property
    def yt_cookie_args(self) -> list[str]:
        """yt-dlp cookie arguments (see YT_COOKIES_FILE / YT_COOKIES_BROWSER)."""
        if self.yt_cookies_file:
            return ["--cookies", self.yt_cookies_file]
        if self.yt_cookies_browser.lower() in ("", "none", "off", "0"):
            return []
        return ["--cookies-from-browser", self.yt_cookies_browser]


@dataclass(frozen=True)
class SmartClipsSettings:
    """Motion / text-density scoring used when cutting clips out of a long video."""
    enabled: bool
    static_score: float
    spike_cap: float
    static_penalty: float
    text_penalty: float
    text_topn: int
    text_probe_fps: float
    text_frame_w: int
    east_model: str
    east_conf: float
    east_size: int
    text_full_cover: float
    text_clean_thr: float
    text_margin: float

    @classmethod
    def load(cls) -> "SmartClipsSettings":
        return cls(
            enabled=_bool("SMART_CLIP_SELECTION", True),
            static_score=_float("SMART_STATIC_SCORE", 0.012),
            spike_cap=_float("SMART_SPIKE_CAP", 0.35),
            static_penalty=_float("SMART_STATIC_PENALTY", 0.6),
            text_penalty=_float("SMART_TEXT_PENALTY", 0.7),
            text_topn=_int("SMART_TEXT_TOPN", 4),
            text_probe_fps=_float("SMART_TEXT_PROBE_FPS", 2.0),
            text_frame_w=_int("SMART_TEXT_FRAME_W", 320),
            east_model=_str(
                "SMART_EAST_MODEL",
                os.path.join(BASE_DIR, "assets", "frozen_east_text_detection.pb"),
            ),
            east_conf=_float("SMART_EAST_CONF", 0.5),
            east_size=_int("SMART_EAST_SIZE", 320),
            text_full_cover=_float("SMART_TEXT_FULL_COVER", 0.10),
            text_clean_thr=_float("SMART_TEXT_CLEAN_THR", 0.5),
            text_margin=_float("SMART_TEXT_MARGIN", 0.4),
        )


_DEFAULT_FOOTAGE_CHANNELS = [
    "https://www.youtube.com/@UFCEurasia/shorts",
    "https://www.youtube.com/@ufc/shorts",
    "https://www.youtube.com/@PFLMMA/shorts",
    "https://www.youtube.com/@RAFwrestling/shorts",
]


@dataclass(frozen=True)
class FootageSettings:
    channels: list[str] = field(default_factory=list)
    embed_model: str = "gemini-embedding-001"
    embed_dim: int = 768
    min_score: float = 0.45
    recency_bonus: float = 0.12
    recency_days: float = 730.0
    index_rpm: float = 12.0
    off_topic_penalty: float = 0.35
    foreign_cofighter_penalty: float = 0.3
    matchup_bonus: float = 0.2
    hook_bonus: float = 0.3
    alternates_per_scene: int = 4
    org_match_bonus: float = 0.5
    org_ufc_penalty: float = 0.6
    org_off_action_penalty: float = 0.3

    @classmethod
    def load(cls) -> "FootageSettings":
        return cls(
            channels=_list("FOOTAGE_CHANNELS", _DEFAULT_FOOTAGE_CHANNELS),
            embed_model=_str("FOOTAGE_EMBED_MODEL", "gemini-embedding-001"),
            embed_dim=_int("FOOTAGE_EMBED_DIM", 768),
            min_score=_float("FOOTAGE_MIN_SCORE", 0.45),
            recency_bonus=_float("FOOTAGE_RECENCY_BONUS", 0.12),
            recency_days=_float("FOOTAGE_RECENCY_DAYS", 730.0),
            index_rpm=_float("FOOTAGE_INDEX_RPM", 12.0),
            off_topic_penalty=_float("FOOTAGE_OFF_TOPIC_PENALTY", 0.35),
            foreign_cofighter_penalty=_float("FOOTAGE_FOREIGN_COFIGHTER_PENALTY", 0.3),
            matchup_bonus=_float("FOOTAGE_MATCHUP_BONUS", 0.2),
            hook_bonus=_float("FOOTAGE_HOOK_BONUS", 0.3),
            alternates_per_scene=_int("FOOTAGE_ALTERNATES", 4),
            org_match_bonus=_float("FOOTAGE_ORG_MATCH_BONUS", 0.5),
            org_ufc_penalty=_float("FOOTAGE_ORG_UFC_PENALTY", 0.6),
            org_off_action_penalty=_float("FOOTAGE_ORG_OFF_ACTION_PENALTY", 0.3),
        )


@dataclass(frozen=True)
class PublishingSettings:
    github_media_token: str
    github_media_repo: str
    github_delete_after_publish: bool
    instagram_api_sni: str          # SNI override for graph.instagram.com ("" disables)

    @classmethod
    def load(cls) -> "PublishingSettings":
        return cls(
            github_media_token=_str("GITHUB_MEDIA_TOKEN"),
            github_media_repo=_str("GITHUB_MEDIA_REPO"),
            github_delete_after_publish=_str("GITHUB_MEDIA_DELETE_AFTER_PUBLISH", "1") == "1",
            instagram_api_sni=_str("INSTAGRAM_API_SNI", "i.instagram.com"),
        )


@dataclass(frozen=True)
class FactsSettings:
    ttl_days: float
    pool_size: int
    contact: str                    # goes into the Wikimedia User-Agent

    @classmethod
    def load(cls) -> "FactsSettings":
        return cls(
            ttl_days=_float("FIGHTER_FACTS_TTL_DAYS", 14.0),
            pool_size=_int("FIGHTER_FACTS_POOL", 14),
            contact=_str("FIGHTER_FACTS_CONTACT", "https://t.me/playitnews"),
        )


@dataclass(frozen=True)
class DecisionsSettings:
    """Gemini Decisions API (calibrated yes/no answers, zero output tokens)."""
    enabled: bool                   # GEMINI_DECISION_ENABLED — use it for the relevance filter / clip frame check
    model: str
    timeout_s: float
    relevance_threshold: float      # default P(yes) needed to keep an article (project can override)
    frame_match_threshold: float    # P(yes) below which a candidate clip frame is discarded

    @classmethod
    def load(cls) -> "DecisionsSettings":
        return cls(
            enabled=_bool("GEMINI_DECISION_ENABLED", False),
            model=_str("GEMINI_DECISION_MODEL", "gemini-decision-2"),
            timeout_s=_float("GEMINI_DECISION_TIMEOUT_S", 30.0),
            relevance_threshold=_float("GEMINI_DECISION_RELEVANCE_THRESHOLD", 0.5),
            frame_match_threshold=_float("GEMINI_DECISION_FRAME_THRESHOLD", 0.2),
        )


@dataclass(frozen=True)
class DashboardSettings:
    cloudflared_log: str
    public_url: str
    max_upload_mb: int
    files_retention_days: int

    @classmethod
    def load(cls) -> "DashboardSettings":
        return cls(
            cloudflared_log=_str("CLOUDFLARED_LOG")
            or os.path.join(tempfile.gettempdir(), "cloudflared_playitnews.log"),
            public_url=_str("DASHBOARD_PUBLIC_URL").rstrip("/"),
            max_upload_mb=max(1, _int("DASHBOARD_MAX_UPLOAD_MB", 500)),
            # 0 = disable the stale-file sweep
            files_retention_days=max(0, _int("FILES_RETENTION_DAYS", 14)),
        )


@dataclass(frozen=True)
class Settings:
    tts: TTSSettings
    video: VideoSettings
    smart_clips: SmartClipsSettings
    footage: FootageSettings
    publishing: PublishingSettings
    facts: FactsSettings
    decisions: DecisionsSettings
    dashboard: DashboardSettings

    @classmethod
    def load(cls) -> "Settings":
        return cls(
            tts=TTSSettings.load(),
            video=VideoSettings.load(),
            smart_clips=SmartClipsSettings.load(),
            footage=FootageSettings.load(),
            publishing=PublishingSettings.load(),
            facts=FactsSettings.load(),
            decisions=DecisionsSettings.load(),
            dashboard=DashboardSettings.load(),
        )


# ---------------------------------------------------------------------------
# live proxy
# ---------------------------------------------------------------------------

def _env_mtime() -> float:
    try:
        return os.path.getmtime(ENV_PATH)
    except OSError:
        return 0.0


class _LiveSettings:
    """Attribute proxy over the current ``Settings`` snapshot.

    Rebuilds the snapshot when ``.env`` changes on disk (the whole file is
    re-applied with ``override=True`` so removed/rotated values are picked
    up too). Thread-safe; the check is a single ``os.stat`` per access.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._mtime = _env_mtime()
        self._current = Settings.load()

    def _snapshot(self) -> Settings:
        mtime = _env_mtime()
        if mtime != self._mtime:
            with self._lock:
                if mtime != self._mtime:
                    load_dotenv(ENV_PATH, override=True)
                    self._current = Settings.load()
                    self._mtime = mtime
        return self._current

    def reload(self) -> Settings:
        with self._lock:
            load_dotenv(ENV_PATH, override=True)
            self._current = Settings.load()
            self._mtime = _env_mtime()
        return self._current

    def snapshot(self) -> Settings:
        """Immutable snapshot of the current settings (for long loops)."""
        return self._snapshot()

    def __getattr__(self, name: str):
        return getattr(self._snapshot(), name)


settings = _LiveSettings()
