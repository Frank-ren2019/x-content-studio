from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    username: str
    password: str


class SourceIn(BaseModel):
    name: str
    source_type: str = Field(
        pattern="^(rss|github|github_issues|hackernews|stackexchange|reddit|v2ex|tg_channel|manual_x|manual_github)$"
    )
    url: str = ""
    config: dict = {}
    enabled: bool = True
    interval_minutes: int = 60


class GenerateIn(BaseModel):
    angle: str = Field(default="automation", pattern="^(automation|cost|limitation|comparison|client|general)$")
    experience_ids: list[int] = []
    test_record_id: int | None = None
    post_type: str = Field(
        default="workflow",
        pattern="^(tools_list|tool_deep_dive|tutorial|workflow|comparison|build_log|qa|opinion_take|quick|breakdown|opinion|thread)$",
    )
    language: str = Field(default="en", pattern="^(en|zh)$")
    style_id: int | None = None


class RecommendIn(BaseModel):
    refresh: bool = False


class AnalyzeBatchIn(BaseModel):
    """批量分析入参：单次条数有上限，前端循环调用以显示进度。"""

    limit: int = 5
    status: str = Field(default="new", pattern="^(new|analyzed)$")


class StyleIn(BaseModel):
    name: str
    description: str = ""
    sample_text: str = ""
    source_url: str = ""
    enabled: bool = True


class StyleAnalyzeIn(BaseModel):
    text: str = ""
    url: str = ""


class OpinionExpandIn(BaseModel):
    text: str
    language: str = Field(default="zh", pattern="^(en|zh)$")
    style_id: int | None = None
    count: int = 3


class OpinionSaveIn(BaseModel):
    item_id: int
    content: str
    language: str = Field(default="zh", pattern="^(en|zh)$")
    style_id: int | None = None


class ComplaintScanIn(BaseModel):
    days: int = 7
    limit: int = 12


class ImportXIn(BaseModel):
    url: str


class DraftUpdateIn(BaseModel):
    content: str | None = None
    thread_parts: list[str] | None = None
    reviewer_note: str | None = None


class ScheduleIn(BaseModel):
    scheduled_at: str


class ExperienceIn(BaseModel):
    category: str = ""
    title: str
    context: str = ""
    what_i_did: str = ""
    result: str = ""
    limitation: str = ""
    snippet: str = ""
    tags: list[str] = []
    enabled: bool = True


class TestRecordIn(BaseModel):
    tool_name: str = ""
    task: str = ""
    setup_minutes: int = 0
    steps: str = ""
    output_quality: int = 0
    failure_modes: str = ""
    cost: str = ""
    verdict: str = ""


class GeneralSettingsIn(BaseModel):
    max_posts_per_day: int | None = None
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None
    x_client_id: str | None = None
    x_client_secret: str | None = None
    x_redirect_uri: str | None = None
    github_token: str | None = None
    translate_provider: str | None = None
