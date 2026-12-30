from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Runtime connection (least-privilege sterilink_app role).
    database_url: str
    # Superuser connection for maintenance only: seeding (TRUNCATE) and the
    # test harness (creating/dropping throwaway databases, loading schema).
    # Falls back to database_url when unset.
    admin_database_url: str = ""
    mongo_url: str = "mongodb://127.0.0.1:27017"
    mongo_db: str = "sterilink_events"
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 480
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    # Used only to format times inside notification text; data stays timestamptz.
    display_timezone: str = "Asia/Kolkata"

    # Demo Mode: allows the shared simulation clock to run faster (100x) for
    # project demonstrations. Leave false for any real operational use: then
    # the workflow always runs on real time and the speed cannot be changed.
    demo_mode: bool = False

    # AI NL->SQL assistant.
    # llm_provider: "gemini" (needs gemini_api_key) or "stub" (offline fallback).
    llm_provider: str = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    # Read-only connection the assistant's generated SQL runs through, so a bad
    # query can never write. Defaults to the sterilink_readonly role.
    readonly_database_url: str = (
        "postgresql://sterilink_readonly:readonly_change_me@127.0.0.1:5432/sterilink"
    )

    class Config:
        env_file = ".env"


settings = Settings()
