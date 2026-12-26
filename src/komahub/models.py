from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class DevicePresetId(str, Enum):
    KOREADER = "koreader"
    KINDLE_PW = "kindle_pw"
    KINDLE_COLORSOFT = "kindle_colorsoft"
    KOBO_LIBRA = "kobo_libra"
    KOBO_COLOUR = "kobo_colour"
    TABLET = "tablet"
    MOBILE = "mobile"
    ORIGINAL = "original"


class OutputFormat(str, Enum):
    CBZ = "cbz"
    EPUB = "epub"
    KEPUB = "kepub"
    PDF = "pdf"
    IMAGES_ZIP = "images_zip"


class ImageEncoding(str, Enum):
    PNG = "png"
    WEBP = "webp"
    JPEG = "jpeg"


class ReadingDirection(str, Enum):
    RTL = "rtl"
    LTR = "ltr"


class SpreadMode(str, Enum):
    KEEP = "keep"
    SPLIT_RTL = "split_rtl"
    SPLIT_LTR = "split_ltr"
    ROTATE = "rotate"


class DevicePreset(BaseModel):
    id: str
    name: str
    description: str = ""
    target_width: int | None = None
    target_height: int | None = None
    grayscale: bool = False
    preserve_color_pages: bool = False
    eink_4bit: bool = False
    dither: bool = False
    auto_levels: bool = False
    anti_moire: bool = False
    contrast: float = 1.0
    gamma: float = 1.0
    auto_crop: bool = False
    crop_black_borders: bool = False
    crop_threshold: int = 245
    remove_blank_pages: bool = False
    slice_webtoon: bool = False
    panel_split: bool = False
    image_encoding: ImageEncoding = ImageEncoding.PNG
    quality: int = 90
    default_output_format: OutputFormat = OutputFormat.CBZ
    reading_direction: ReadingDirection = ReadingDirection.RTL
    spread_mode: SpreadMode = SpreadMode.KEEP
    max_size_mb: float | None = None
    is_custom: bool = False


class CustomPresetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = ""
    target_width: int | None = Field(default=1264, ge=200, le=8000)
    target_height: int | None = Field(default=1680, ge=200, le=8000)
    grayscale: bool = True
    preserve_color_pages: bool = False
    eink_4bit: bool = False
    dither: bool = False
    auto_levels: bool = True
    anti_moire: bool = True
    contrast: float = Field(default=1.08, ge=0.5, le=2.5)
    gamma: float = Field(default=1.05, ge=0.5, le=2.5)
    auto_crop: bool = True
    crop_black_borders: bool = True
    crop_threshold: int = Field(default=244, ge=180, le=254)
    remove_blank_pages: bool = False
    slice_webtoon: bool = False
    panel_split: bool = False
    image_encoding: ImageEncoding = ImageEncoding.WEBP
    quality: int = Field(default=88, ge=10, le=100)
    default_output_format: OutputFormat = OutputFormat.CBZ
    reading_direction: ReadingDirection = ReadingDirection.RTL
    spread_mode: SpreadMode = SpreadMode.KEEP
    max_size_mb: float | None = Field(default=None, gt=0.01, le=2000.0)


class SeriesCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    author: str = ""
    artist: str = ""
    description: str = ""
    language: str = "pt-BR"
    reading_direction: ReadingDirection = ReadingDirection.RTL
    status: str = "unknown"  # ongoing, completed, hiatus, unknown
    library_id: int = 1
    tags: list[str] = Field(default_factory=list)


class SeriesUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    author: str | None = None
    artist: str | None = None
    description: str | None = None
    language: str | None = None
    reading_direction: ReadingDirection | None = None
    status: str | None = None
    library_id: int | None = None
    tags: list[str] | None = None
    anilist_id: int | None = None
    chapters_per_volume: int | None = Field(default=None, ge=1, le=50)
    expected_volumes: int | None = Field(default=None, ge=0)
    expected_chapters: int | None = Field(default=None, ge=0)


class ChapterOut(BaseModel):
    id: int
    series_id: int
    number: str
    volume: str | None = None
    title: str = ""
    source_name: str = "local"
    page_count: int = 0
    size_bytes: int = 0
    created_at: str


class ExportOut(BaseModel):
    id: int
    series_id: int
    series_title: str = ""
    title: str
    volume: str | None = None
    format: OutputFormat
    preset_id: str
    file_name: str
    file_size: int
    original_size: int = 0
    savings_percent: float = 0.0
    kosync_hash: str = ""
    page_count: int
    chapter_ids: list[int] = Field(default_factory=list)
    created_at: str
    part_export_ids: list[int] = Field(default_factory=list)


class SeriesOut(BaseModel):
    id: int
    library_id: int = 1
    title: str
    author: str = ""
    artist: str = ""
    description: str = ""
    language: str = "pt-BR"
    reading_direction: ReadingDirection = ReadingDirection.RTL
    status: str = "unknown"
    tags: list[str] = Field(default_factory=list)
    categories: list[int] = Field(default_factory=list)
    anilist_id: int | None = None
    has_cover: bool = False
    source_info: str = ""
    chapter_count: int = 0
    read_chapters_count: int = 0
    read_status: str = "unread"  # unread, reading, completed
    is_favorite: bool = False
    chapters_per_volume: int = 8
    expected_volumes: int | None = None
    expected_chapters: int | None = None
    export_count: int = 0
    total_pages: int = 0
    created_at: str
    updated_at: str


class SeriesDetailOut(SeriesOut):
    chapters: list[ChapterOut] = Field(default_factory=list)
    exports: list[ExportOut] = Field(default_factory=list)


class LocalImportRequest(BaseModel):
    path: str = Field(min_length=1)
    series_id: int | None = None
    series_title: str | None = None
    chapter_number: str | None = None
    volume: str | None = None
    language: str = "pt-BR"
    reading_direction: ReadingDirection = ReadingDirection.RTL
    selected_paths: list[str] | None = None
    skip_duplicates: bool = True


class ConvertRequest(BaseModel):
    series_id: int
    chapter_ids: list[int] = Field(min_length=1)
    output_format: OutputFormat = OutputFormat.CBZ
    preset_id: str = DevicePresetId.KOREADER.value
    export_title: str | None = None
    volume: str | None = None
    # Optional per-job overrides (None = inherit from preset)
    auto_crop: bool | None = None
    crop_black_borders: bool | None = None
    grayscale: bool | None = None
    preserve_color_pages: bool | None = None
    eink_4bit: bool | None = None
    dither: bool | None = None
    auto_levels: bool | None = None
    anti_moire: bool | None = None
    contrast: float | None = Field(default=None, ge=0.5, le=2.5)
    gamma: float | None = Field(default=None, ge=0.5, le=2.5)
    spread_mode: SpreadMode | None = None
    remove_blank_pages: bool | None = None
    slice_webtoon: bool | None = None
    panel_split: bool | None = None
    reading_direction: ReadingDirection | None = None
    image_encoding: ImageEncoding | None = None
    quality: int | None = Field(default=None, ge=10, le=100)
    max_width: int | None = Field(default=None, ge=200, le=8000)
    max_height: int | None = Field(default=None, ge=200, le=8000)
    max_size_mb: float | None = Field(default=None, gt=0.001, le=2000.0)
    include_comic_info: bool = True
    generate_bubbles: bool | None = None
    bubble_confidence: float | None = Field(default=None, ge=0.05, le=0.95)
    include_free_text: bool | None = None


class PreviewPageRequest(BaseModel):
    chapter_id: int
    page_index: int = Field(default=0, ge=0)
    preset_id: str = DevicePresetId.KOREADER.value
    auto_crop: bool | None = None
    crop_black_borders: bool | None = None
    grayscale: bool | None = None
    preserve_color_pages: bool | None = None
    eink_4bit: bool | None = None
    dither: bool | None = None
    auto_levels: bool | None = None
    anti_moire: bool | None = None
    contrast: float | None = Field(default=None, ge=0.5, le=2.5)
    gamma: float | None = Field(default=None, ge=0.5, le=2.5)
    spread_mode: SpreadMode | None = None
    slice_webtoon: bool | None = None
    panel_split: bool | None = None
    image_encoding: ImageEncoding | None = None
    quality: int | None = Field(default=None, ge=10, le=100)
    max_width: int | None = Field(default=None, ge=200, le=8000)
    max_height: int | None = Field(default=None, ge=200, le=8000)


class BatchVolumeRequest(BaseModel):
    series_id: int
    chapters_per_volume: int = Field(default=4, ge=1, le=50)
    start_volume: int = Field(default=1, ge=1)
    use_existing_volume_field: bool = False
    output_format: OutputFormat = OutputFormat.CBZ
    preset_id: str = DevicePresetId.KOREADER.value
    auto_crop: bool | None = None
    crop_black_borders: bool | None = None
    grayscale: bool | None = None
    preserve_color_pages: bool | None = None
    eink_4bit: bool | None = None
    dither: bool | None = None
    auto_levels: bool | None = None
    anti_moire: bool | None = None
    contrast: float | None = None
    gamma: float | None = None
    spread_mode: SpreadMode | None = None
    remove_blank_pages: bool | None = None
    slice_webtoon: bool | None = None
    panel_split: bool | None = None
    reading_direction: ReadingDirection | None = None
    image_encoding: ImageEncoding | None = None
    quality: int | None = Field(default=None, ge=10, le=100)
    max_width: int | None = Field(default=None, ge=200, le=8000)
    max_height: int | None = Field(default=None, ge=200, le=8000)
    max_size_mb: float | None = Field(default=None, gt=0.001, le=2000.0)
    include_comic_info: bool = True
    generate_bubbles: bool | None = None
    bubble_confidence: float | None = Field(default=None, ge=0.05, le=0.95)
    include_free_text: bool | None = None


class JobOut(BaseModel):
    id: str
    kind: str
    title: str
    status: str  # queued, running, completed, failed
    progress: float = 0.0
    current_step: int = 0
    total_steps: int = 0
    message: str = ""
    result_export_ids: list[int] = Field(default_factory=list)
    result_meta: dict[str, Any] = Field(default_factory=dict)
    error: str = ""
    created_at: str
    updated_at: str


class HealthIssue(BaseModel):
    severity: str  # warning, error, info
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class SeriesHealthOut(BaseModel):
    series_id: int
    series_title: str
    score: int  # 0..100
    total_chapters: int
    total_pages: int
    total_size_bytes: int
    missing_chapters: list[int] = Field(default_factory=list)
    duplicate_chapters: list[str] = Field(default_factory=list)
    corrupt_pages: list[dict[str, Any]] = Field(default_factory=list)
    low_res_pages: list[dict[str, Any]] = Field(default_factory=list)
    webtoon_pages_detected: int = 0
    spread_pages_detected: int = 0
    issues: list[HealthIssue] = Field(default_factory=list)


# ---- Visual Chapter Page Editor & Panel View ----


class PageReorderRequest(BaseModel):
    order: list[int] = Field(min_length=1)


class PageDeleteRequest(BaseModel):
    indices: list[int] = Field(min_length=1)


class PageRotateRequest(BaseModel):
    degrees: int = Field(default=90)  # 90, 180, 270, -90


class PanelBox(BaseModel):
    index: int
    x: float  # normalized 0..1
    y: float
    w: float
    h: float


class PagePanelsOut(BaseModel):
    chapter_id: int
    page_index: int
    width: int
    height: int
    direction: str
    panels: list[PanelBox] = Field(default_factory=list)


# ---- Series Update Monitor (Arr-lite for OPDS / Plugins) ----


class SeriesWatchCreate(BaseModel):
    series_id: int
    source_type: str = Field(pattern="^(plugin|opds)$")
    source_id: str = Field(min_length=1)
    work_id: str = Field(min_length=1)
    work_title: str = ""


class SeriesWatchOut(BaseModel):
    id: int
    series_id: int
    series_title: str = ""
    source_type: str
    source_id: str
    work_id: str
    work_title: str = ""
    last_checked_at: str | None = None
    latest_remote_chapter: str = ""
    new_chapters_count: int = 0
    new_chapters: list[dict[str, Any]] = Field(default_factory=list)
    created_at: str


# ---- Dashboard & Reading Progress ----


class ReadingProgressUpdate(BaseModel):
    series_id: int
    chapter_id: int
    page_index: int = Field(ge=0)
    total_pages: int = Field(ge=1)
    mode: str = "rtl"


class ReadingProgressOut(BaseModel):
    series_id: int
    chapter_id: int
    page_index: int
    total_pages: int
    percent: float
    mode: str
    updated_at: str


class ExportTargetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    path: str = Field(min_length=1)


class ExportTargetOut(BaseModel):
    id: int
    name: str
    path: str
    exists: bool
    created_at: str


class ExportCopyRequest(BaseModel):
    target_id: int | None = None
    destination_path: str | None = None
    export_ids: list[int] = Field(min_length=1)


class WatchScanRequest(BaseModel):
    folder_path: str | None = None


class OpdsFeedCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=5)
    username: str = ""
    password: str = ""


class OpdsFeedOut(BaseModel):
    id: int
    name: str
    url: str
    has_auth: bool = False
    created_at: str


class OpdsLink(BaseModel):
    href: str
    rel: str = ""
    type: str = ""
    title: str = ""


class OpdsEntryOut(BaseModel):
    id: str = ""
    title: str
    summary: str = ""
    author: str = ""
    cover_url: str | None = None
    navigation_links: list[OpdsLink] = Field(default_factory=list)
    acquisition_links: list[OpdsLink] = Field(default_factory=list)


class OpdsBrowseOut(BaseModel):
    title: str = ""
    feed_url: str
    version: str = "1.2"
    next_url: str | None = None
    search_url: str | None = None
    entries: list[OpdsEntryOut] = Field(default_factory=list)


class OpdsImportRequest(BaseModel):
    feed_id: int | None = None
    download_url: str = Field(min_length=5)
    series_title: str = Field(min_length=1)
    chapter_title: str = ""
    chapter_number: str = "1"
    volume: str | None = None
    series_id: int | None = None
    author: str = ""
    summary: str = ""


class PluginConfigFieldOut(BaseModel):
    key: str
    label: str
    type: str = "text"
    default: Any = ""
    required: bool = False
    placeholder: str = ""
    description: str = ""
    options: list[str] = Field(default_factory=list)


class ConnectorManifestOut(BaseModel):
    id: str
    name: str
    version: str
    description: str
    author: str = "Community"
    languages: list[str] = Field(default_factory=lambda: ["multi"])
    builtin: bool = False
    supports_search: bool = True
    homepage: str = ""
    source_file: str = ""
    runtime: str = "python"
    config_schema: list[PluginConfigFieldOut] = Field(default_factory=list)


class PluginSettingsUpdate(BaseModel):
    settings: dict[str, Any] = Field(default_factory=dict)


class PluginRepoCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=3)


class PluginRepoOut(BaseModel):
    id: int
    name: str
    url: str
    created_at: str


class PluginRepoItemOut(BaseModel):
    id: str
    name: str
    version: str = "1.0.0"
    description: str = ""
    author: str = "Community"
    languages: list[str] = Field(default_factory=lambda: ["multi"])
    kind: str = "python"  # python | cli_manifest
    entry_url: str
    sha256: str = ""
    installed: bool = False
    installed_version: str = ""


class PluginInstallRequest(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    entry_url: str = Field(min_length=3)
    kind: str = Field(default="python", pattern="^(python|cli_manifest)$")
    sha256: str = ""


class WatchAutomationConfig(BaseModel):
    enabled: bool = False
    folder_path: str = ""
    interval_seconds: int = Field(default=20, ge=5, le=3600)
    auto_convert: bool = False
    preset_id: str = "koreader"
    output_format: OutputFormat = OutputFormat.CBZ
    auto_copy_target_id: int | None = None
    generate_bubbles: bool | None = None
    bubble_confidence: float | None = Field(default=None, ge=0.05, le=0.95)
    include_free_text: bool | None = None


class WatchAutomationStatusOut(BaseModel):
    config: WatchAutomationConfig
    effective_folder: str
    daemon_running: bool = False
    last_run_at: str | None = None
    last_imported_count: int = 0
    total_auto_imported: int = 0
    last_error: str = ""


# ---- v1.0 Models: Libraries, Categories, Reading Lists, Multi-User Profiles, Read Toggle, Global Schedule ----


class LibraryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = ""
    default_direction: ReadingDirection = ReadingDirection.RTL
    root_path: str = ""


class LibraryOut(BaseModel):
    id: int
    name: str
    description: str = ""
    default_direction: str = "rtl"
    root_path: str = ""
    series_count: int = 0
    created_at: str


class CategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    color: str = "#f97316"


class CategoryOut(BaseModel):
    id: int
    name: str
    color: str = "#f97316"
    series_count: int = 0
    created_at: str


class SeriesCategoriesUpdate(BaseModel):
    category_ids: list[int] = Field(default_factory=list)


class ReadingListCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""


class ReadingListItemAdd(BaseModel):
    series_id: int
    chapter_id: int | None = None
    note: str = ""


class ReadingListReorder(BaseModel):
    item_ids: list[int] = Field(min_length=1)


class ReadingListItemOut(BaseModel):
    id: int
    reading_list_id: int
    position: int
    series_id: int
    series_title: str = ""
    chapter_id: int | None = None
    chapter_number: str = ""
    chapter_title: str = ""
    note: str = ""
    has_cover: bool = False


class ReadingListOut(BaseModel):
    id: int
    name: str
    description: str = ""
    item_count: int = 0
    items: list[ReadingListItemOut] = Field(default_factory=list)
    created_at: str


class ProfileCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    color: str = "#f97316"


class ProfileOut(BaseModel):
    id: int
    name: str
    color: str = "#f97316"
    created_at: str


class MarkReadRequest(BaseModel):
    read: bool = True


class CoverFromPageRequest(BaseModel):
    chapter_id: int
    page_index: int = Field(default=0, ge=0)


class GlobalMonitorSchedule(BaseModel):
    enabled: bool = False
    interval_hours: int = Field(default=6, ge=1, le=168)
    auto_import_new: bool = False


class GlobalMonitorStatusOut(BaseModel):
    config: GlobalMonitorSchedule
    daemon_running: bool = False
    last_run_at: str | None = None
    last_new_count: int = 0
    last_error: str = ""


class UserPreferences(BaseModel):
    theme: str = Field(default="sumi", pattern="^(sumi|washi|eink)$")
    accent: str = Field(default="vermilion", pattern="^(vermilion|indigo|emerald|sakura|mono)$")
    grid_density: str = Field(default="comfortable", pattern="^(compact|comfortable|large)$")
    show_dashboard_stats: bool = True
    default_reading_direction: str = Field(default="rtl", pattern="^(rtl|ltr)$")
    reader_default_mode: str = Field(default="rtl", pattern="^(rtl|panel_rtl|double_rtl|ltr|webtoon)$")
    reader_default_fit: str = Field(default="fit-height", pattern="^(fit-height|fit-width|original)$")
    reader_default_filter: str = Field(default="none", pattern="^(none|sepia|eink)$")
    reader_auto_next_chapter: bool = True
    converter_default_preset: str = "koreader"
    converter_default_format: str = Field(default="cbz", pattern="^(cbz|kepub|epub|pdf|images_zip)$")
    converter_default_quality: int = Field(default=88, ge=10, le=100)
    converter_default_max_mb: float | None = Field(default=None, gt=0.0, le=2000.0)
    default_language: str = "pt-BR"
    server_display_name: str = Field(default="KomaHub", min_length=1, max_length=60)
    generate_bubbles_on_export: bool = False
    bubble_default_confidence: float = Field(default=0.35, ge=0.05, le=0.95)
    bubble_include_free_text: bool = False


class UserPreferencesUpdate(BaseModel):
    theme: str | None = Field(default=None, pattern="^(sumi|washi|eink)$")
    accent: str | None = Field(default=None, pattern="^(vermilion|indigo|emerald|sakura|mono)$")
    grid_density: str | None = Field(default=None, pattern="^(compact|comfortable|large)$")
    show_dashboard_stats: bool | None = None
    default_reading_direction: str | None = Field(default=None, pattern="^(rtl|ltr)$")
    reader_default_mode: str | None = Field(default=None, pattern="^(rtl|panel_rtl|double_rtl|ltr|webtoon)$")
    reader_default_fit: str | None = Field(default=None, pattern="^(fit-height|fit-width|original)$")
    reader_default_filter: str | None = Field(default=None, pattern="^(none|sepia|eink)$")
    reader_auto_next_chapter: bool | None = None
    converter_default_preset: str | None = None
    converter_default_format: str | None = Field(default=None, pattern="^(cbz|kepub|epub|pdf|images_zip)$")
    converter_default_quality: int | None = Field(default=None, ge=10, le=100)
    converter_default_max_mb: float | None = Field(default=None, gt=0.0, le=2000.0)
    clear_converter_max_mb: bool = False
    default_language: str | None = None
    server_display_name: str | None = Field(default=None, min_length=1, max_length=60)
    generate_bubbles_on_export: bool | None = None
    bubble_default_confidence: float | None = Field(default=None, ge=0.05, le=0.95)
    bubble_include_free_text: bool | None = None


class PluginErrorOut(BaseModel):
    file: str
    error: str


class ConnectorSearchItem(BaseModel):
    work_id: str
    title: str
    author: str = ""
    description: str = ""
    cover_url: str | None = None
    language: str = "multi"
    extra: dict[str, Any] = Field(default_factory=dict)


class ConnectorChapterItem(BaseModel):
    chapter_id: str
    number: str
    title: str = ""
    volume: str | None = None
    language: str = "multi"
    format_hint: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)


class ConnectorImportRequest(BaseModel):
    connector_id: str
    work_id: str
    work_title: str
    author: str = ""
    description: str = ""
    cover_url: str | None = None
    language: str = "pt-BR"
    series_id: int | None = None
    chapters: list[ConnectorChapterItem] = Field(min_length=1)


class MetadataCandidate(BaseModel):
    anilist_id: int
    title: str
    native_title: str = ""
    english_title: str = ""
    author: str = ""
    artist: str = ""
    description: str = ""
    genres: list[str] = Field(default_factory=list)
    volumes: int | None = None
    chapters: int | None = None
    cover_url: str | None = None
    status: str = ""


class MetadataApplyRequest(BaseModel):
    anilist_id: int
    title: str | None = None
    author: str = ""
    artist: str = ""
    description: str = ""
    genres: list[str] = Field(default_factory=list)
    cover_url: str | None = None
    volumes: int | None = None
    chapters: int | None = None


# ---- v1.2 Models: Tankōbon Volume Builder, Volume Covers, Favorites, Bookmarks & Bulk Actions ----


class ChapterUpdate(BaseModel):
    number: str | None = None
    title: str | None = None
    volume: str | None = None
    clear_volume: bool = False


class VolumeAutoAssignRequest(BaseModel):
    chapters_per_volume: int = Field(default=8, ge=1, le=50)
    start_volume: int = Field(default=1, ge=1)
    overwrite_existing: bool = True


class VolumeCoverFromPageRequest(BaseModel):
    chapter_id: int
    page_index: int = Field(default=0, ge=0)


class VolumeExportRequest(BaseModel):
    output_format: OutputFormat = OutputFormat.CBZ
    preset_id: str = DevicePresetId.KOREADER.value
    only_complete: bool = False
    generate_bubbles: bool | None = None
    bubble_confidence: float | None = Field(default=None, ge=0.05, le=0.95)
    include_free_text: bool | None = None


class FavoriteToggleRequest(BaseModel):
    favorite: bool = True


class BookmarkCreate(BaseModel):
    series_id: int
    chapter_id: int
    page_index: int = Field(ge=0)
    note: str = ""


class BookmarkOut(BaseModel):
    id: int
    profile_id: int
    series_id: int
    series_title: str = ""
    chapter_id: int
    chapter_number: str = ""
    page_index: int
    note: str = ""
    has_cover: bool = False
    created_at: str


class BulkSeriesActionRequest(BaseModel):
    series_ids: list[int] = Field(min_length=1)
    action: str = Field(pattern="^(mark_read|mark_unread|favorite|unfavorite|set_library|add_category|delete)$")
    library_id: int | None = None
    category_id: int | None = None


# ---- KomaBubbles Models ----


class BubbleBoxModel(BaseModel):
    x: float
    y: float
    w: float
    h: float
    kind: str = "manual"
    conf: float = 1.0


class BubblePageUpdate(BaseModel):
    bubbles: list[BubbleBoxModel]
    direction: Literal["rtl", "ltr"] | None = None
    edited: bool = True


class BubbleScanRequest(BaseModel):
    scan_mode: Literal["missing_only", "rescan_unedited", "force"] | None = None
    direction: Literal["rtl", "ltr"] = "rtl"
    confidence: float = Field(default=0.35, ge=0.05, le=0.95)
    include_free_text: bool = False
    path: str | None = None


class BubbleDetectPageRequest(BaseModel):
    chapter_id: int | None = None
    path: str | None = None
    export_id: int | None = None
    page: int = Field(ge=1)
    direction: Literal["rtl", "ltr"] = "rtl"
    confidence: float = Field(default=0.35, ge=0.05, le=0.95)
    include_free_text: bool = False


class BubbleReorderRequest(BaseModel):
    bubbles: list[BubbleBoxModel]
    page_w: int = Field(ge=1)
    page_h: int = Field(ge=1)
    direction: Literal["rtl", "ltr"] = "rtl"


class KoreaderPluginInstallRequest(BaseModel):
    target_dir: str = Field(min_length=1)
