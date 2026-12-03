from app.config import cors_origins, normalize_db_url


def test_hosted_postgres_urls_get_driver():
    assert normalize_db_url("postgres://u:p@h:5432/db") == "postgresql+psycopg://u:p@h:5432/db"
    assert normalize_db_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_db_url("postgresql+psycopg://u@h/db") == "postgresql+psycopg://u@h/db"
    assert normalize_db_url("sqlite:///./dev.db") == "sqlite:///./dev.db"


def test_cors_uses_bare_origin_of_web_url():
    assert cors_origins("https://eagleyecorp.github.io/aivideofilm", "") == ["https://eagleyecorp.github.io"]
    assert cors_origins("https://app.example.com/", " https://staging.example.com/x ,https://app.example.com") == [
        "https://app.example.com", "https://staging.example.com"]
