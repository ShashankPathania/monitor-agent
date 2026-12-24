"""Application configuration loaded from the project-local environment."""

import json
import os
from pathlib import Path
from dotenv import load_dotenv

# DÃ©terminer le chemin racine du projet
BASE_DIR = Path(__file__).resolve().parent.parent

# Charger les variables d'environnement
env_path = BASE_DIR / 'config' / '.env'
if not env_path.exists():
    env_path = BASE_DIR / '.env'

load_dotenv(dotenv_path=env_path)

# ========================================
# GROQ API SETTINGS
# ========================================
GROQ_API_KEY = os.getenv('GROQ_API_KEY', '')
GROQ_MODEL = os.getenv('GROQ_MODEL', 'openai/gpt-oss-20b')
OLLAMA_ENABLED = os.getenv('OLLAMA_ENABLED', 'false').lower() == 'true'
OLLAMA_BASE_URL = os.getenv('OLLAMA_BASE_URL', 'http://127.0.0.1:11434/v1')
OLLAMA_MODEL = os.getenv('OLLAMA_MODEL', 'qwen3:4b')
OLLAMA_PREFER_SIMPLE_TASKS = os.getenv('OLLAMA_PREFER_SIMPLE_TASKS', 'false').lower() == 'true'
OLLAMA_TIMEOUT_SECONDS = float(os.getenv('OLLAMA_TIMEOUT_SECONDS', '120'))

# ========================================
# FIRECRAWL API SETTINGS
# ========================================
FIRECRAWL_API_KEY = os.getenv('FIRECRAWL_API_KEY', '')
FIRECRAWL_PAGE_TIMEOUT_MS = int(os.getenv('FIRECRAWL_PAGE_TIMEOUT_MS', '30000'))
FIRECRAWL_HTTP_TIMEOUT_SECONDS = float(os.getenv('FIRECRAWL_HTTP_TIMEOUT_SECONDS', '40'))
FIRECRAWL_MAX_RESPONSE_BYTES = int(os.getenv('FIRECRAWL_MAX_RESPONSE_BYTES', str(8 * 1024 * 1024)))
FIRECRAWL_MAX_CONTENT_BYTES = int(os.getenv('FIRECRAWL_MAX_CONTENT_BYTES', str(5 * 1024 * 1024)))
FIRECRAWL_MAX_METADATA_BYTES = int(os.getenv('FIRECRAWL_MAX_METADATA_BYTES', str(128 * 1024)))
FIRECRAWL_MAX_SEARCH_RESULTS = int(os.getenv('FIRECRAWL_MAX_SEARCH_RESULTS', '10'))
FIRECRAWL_MAX_BATCH_URLS = int(os.getenv('FIRECRAWL_MAX_BATCH_URLS', '10'))

# ========================================
# BROWSER CAPTURE RESOURCE LIMITS
# ========================================
BROWSER_NAVIGATION_TIMEOUT_MS = int(os.getenv('BROWSER_NAVIGATION_TIMEOUT_MS', '20000'))
BROWSER_MAX_REQUESTS = int(os.getenv('BROWSER_MAX_REQUESTS', '100'))
BROWSER_MAX_RESOURCE_BYTES = int(os.getenv('BROWSER_MAX_RESOURCE_BYTES', str(5 * 1024 * 1024)))
BROWSER_MAX_TOTAL_BYTES = int(os.getenv('BROWSER_MAX_TOTAL_BYTES', str(20 * 1024 * 1024)))
BROWSER_MAX_DOCUMENT_BYTES = int(os.getenv('BROWSER_MAX_DOCUMENT_BYTES', str(5 * 1024 * 1024)))
BROWSER_MAX_DOM_CHARS = int(os.getenv('BROWSER_MAX_DOM_CHARS', str(5 * 1024 * 1024)))
BROWSER_MAX_DOM_NODES = int(os.getenv('BROWSER_MAX_DOM_NODES', '100000'))
BROWSER_MAX_SCREENSHOT_PIXELS = int(os.getenv('BROWSER_MAX_SCREENSHOT_PIXELS', '4000000'))
BROWSER_MAX_SCREENSHOT_BYTES = int(os.getenv('BROWSER_MAX_SCREENSHOT_BYTES', str(8 * 1024 * 1024)))

# ========================================
# ENTITY EXTRACTION RESOURCE LIMITS
# ========================================
ENTITY_EXTRACTION_MAX_CHARS = int(os.getenv('ENTITY_EXTRACTION_MAX_CHARS', '4000'))
ENTITY_EXTRACTION_CONTEXT_MAX_CHARS = int(os.getenv('ENTITY_EXTRACTION_CONTEXT_MAX_CHARS', '2000'))

# ========================================
# GOOGLE APIS SETTINGS
# ========================================
GOOGLE_CREDENTIALS_FILE = os.getenv('GOOGLE_CREDENTIALS_FILE', 'credentials.json')
GOOGLE_SHEET_ID = os.getenv('GOOGLE_SHEET_ID', '')
GOOGLE_SHEET_LOG_TAB = os.getenv('GOOGLE_SHEET_LOG_TAB', 'Log')
GOOGLE_SHEET_COMPARISON_TAB = os.getenv('GOOGLE_SHEET_COMPARISON_TAB', 'Comparison')

# Gmail
GMAIL_SENDER_EMAIL = os.getenv('GMAIL_SENDER_EMAIL', '')
GMAIL_RECIPIENT_EMAIL = os.getenv('GMAIL_RECIPIENT_EMAIL', '')
GMAIL_APP_PASSWORD = os.getenv('GMAIL_APP_PASSWORD', '')

# ========================================
# SECURITY SETTINGS
# ========================================
SECRET_KEY = os.getenv('SECRET_KEY', '')

# ========================================
# APPLICATION SETTINGS
# ========================================
ENV = os.getenv('ENV', 'development')
LOG_LEVEL = os.getenv('LOG_LEVEL', 'INFO')
DEFAULT_CHANGE_THRESHOLD = float(os.getenv('DEFAULT_CHANGE_THRESHOLD', '1.0'))

# ========================================
# LOCAL DEVELOPMENT MONITOR SCRAPER (OPT-IN ONLY)
# ========================================
# Only active when ENV == "development", ALLOW_LOCAL_DEV_MONITORING == true,
# and exact loopback origins are explicitly configured.
ALLOW_LOCAL_DEV_MONITORING = (
    os.getenv("ALLOW_LOCAL_DEV_MONITORING", "false").strip().lower() == "true"
)
LOCAL_DEV_MONITOR_ORIGINS = [
    origin.strip()
    for origin in os.getenv("LOCAL_DEV_MONITOR_ORIGINS", "").split(",")
    if origin.strip()
]
LOCAL_DEV_SCRAPER_CONNECT_TIMEOUT_SECONDS = float(
    os.getenv("LOCAL_DEV_SCRAPER_CONNECT_TIMEOUT_SECONDS", "3.0")
)
LOCAL_DEV_SCRAPER_READ_TIMEOUT_SECONDS = float(
    os.getenv("LOCAL_DEV_SCRAPER_READ_TIMEOUT_SECONDS", "10.0")
)
LOCAL_DEV_SCRAPER_MAX_RESPONSE_BYTES = int(
    os.getenv("LOCAL_DEV_SCRAPER_MAX_RESPONSE_BYTES", str(5 * 1024 * 1024))
)

# Retry settings
MAX_RETRIES = int(os.getenv('MAX_RETRIES', '3'))
RETRY_DELAY = int(os.getenv('RETRY_DELAY', '5'))

# ========================================
# SCHEDULING SETTINGS
# ========================================
DEFAULT_SCHEDULE = os.getenv('DEFAULT_SCHEDULE', 'daily 10:00')
TIMEZONE = os.getenv('TIMEZONE', 'UTC')

# Comma-separated addresses that receive the local administrator role.
# This is intentionally configuration-based so an existing test account can
# be recovered without editing the database manually.
ADMIN_EMAILS = {
    email.strip().lower()
    for email in os.getenv("ADMIN_EMAILS", "").split(",")
    if email.strip()
}

# ========================================
# n8n SETTINGS
# ========================================
N8N_WEBHOOK_URL = os.getenv('N8N_WEBHOOK_URL', '')
N8N_API_KEY = os.getenv('N8N_API_KEY', '')
APPROVAL_TTL_HOURS = int(os.getenv('APPROVAL_TTL_HOURS', '24'))

# ========================================
# PATHS
# ========================================
CONFIG_DIR = BASE_DIR / 'config'
DATA_DIR = BASE_DIR / 'data'
LOGS_DIR = DATA_DIR / 'logs'
SITES_CONFIG_FILE = CONFIG_DIR / 'sites.yaml'

# CrÃ©er les dossiers s'ils n'existent pas
LOGS_DIR.mkdir(parents=True, exist_ok=True)

# ========================================
# VALIDATION
# ========================================
def validate_config():
    """Valide que les configurations critiques sont prÃ©sentes"""
    errors = []

    if not GROQ_API_KEY:
        errors.append("GROQ_API_KEY is not configured")

    if not FIRECRAWL_API_KEY:
        errors.append("FIRECRAWL_API_KEY is not configured")

    if not GOOGLE_SHEET_ID:
        errors.append("GOOGLE_SHEET_ID is not configured")

    if not GMAIL_SENDER_EMAIL or not GMAIL_RECIPIENT_EMAIL:
        errors.append("GMAIL_SENDER_EMAIL and GMAIL_RECIPIENT_EMAIL must be configured")

    if not SECRET_KEY or not SECRET_KEY.strip():
        errors.append("SECRET_KEY must be configured and non-empty")

    if errors:
        error_msg = "\n".join([f"  - {error}" for error in errors])
        raise ValueError(
            f"Configuration invalide :\n{error_msg}\n"
            "Make sure you created a .env file based on .env.example"
        )

    return True

# ========================================
# LLM ROUTER CONFIG
# ========================================
LLM_ROUTER_CONFIG = os.getenv("LLM_ROUTER_CONFIG", "")

def load_llm_router_config() -> dict:
    """Load router config from env JSON or return a sensible default."""
    if LLM_ROUTER_CONFIG:
        try:
            return json.loads(LLM_ROUTER_CONFIG)
        except json.JSONDecodeError:
            raise ValueError("LLM_ROUTER_CONFIG is not valid JSON")
    return {
        "groq_fast": {
            "provider": "openai_compatible",
            "base_url": "https://api.groq.com/openai/v1",
            "api_env": "GROQ_API_KEY",
            "model": GROQ_MODEL,
        },
        "ollama_fallback": {
            "provider": "ollama",
            "base_url": OLLAMA_BASE_URL,
            "api_env": "OLLAMA_API_KEY",
            "model": OLLAMA_MODEL,
            "timeout": OLLAMA_TIMEOUT_SECONDS,
        }
    }

# ========================================
# EXPORT
# ========================================
__all__ = [
    'SECRET_KEY',
    'GROQ_API_KEY',
    'GROQ_MODEL',
    'OLLAMA_ENABLED',
    'OLLAMA_BASE_URL',
    'OLLAMA_MODEL',
    'OLLAMA_PREFER_SIMPLE_TASKS',
    'FIRECRAWL_API_KEY',
    'FIRECRAWL_PAGE_TIMEOUT_MS',
    'FIRECRAWL_HTTP_TIMEOUT_SECONDS',
    'FIRECRAWL_MAX_RESPONSE_BYTES',
    'FIRECRAWL_MAX_CONTENT_BYTES',
    'FIRECRAWL_MAX_METADATA_BYTES',
    'FIRECRAWL_MAX_SEARCH_RESULTS',
    'FIRECRAWL_MAX_BATCH_URLS',
    'BROWSER_NAVIGATION_TIMEOUT_MS',
    'BROWSER_MAX_REQUESTS',
    'BROWSER_MAX_RESOURCE_BYTES',
    'BROWSER_MAX_TOTAL_BYTES',
    'BROWSER_MAX_DOCUMENT_BYTES',
    'BROWSER_MAX_DOM_CHARS',
    'BROWSER_MAX_DOM_NODES',
    'BROWSER_MAX_SCREENSHOT_PIXELS',
    'BROWSER_MAX_SCREENSHOT_BYTES',
    'ENTITY_EXTRACTION_MAX_CHARS',
    'ENTITY_EXTRACTION_CONTEXT_MAX_CHARS',
    'GOOGLE_CREDENTIALS_FILE',
    'GOOGLE_SHEET_ID',
    'GOOGLE_SHEET_LOG_TAB',
    'GOOGLE_SHEET_COMPARISON_TAB',
    'GMAIL_SENDER_EMAIL',
    'GMAIL_RECIPIENT_EMAIL',
    'GMAIL_APP_PASSWORD',
    'ENV',
    'LOG_LEVEL',
    'DEFAULT_CHANGE_THRESHOLD',
    'ALLOW_LOCAL_DEV_MONITORING',
    'LOCAL_DEV_MONITOR_ORIGINS',
    'LOCAL_DEV_SCRAPER_CONNECT_TIMEOUT_SECONDS',
    'LOCAL_DEV_SCRAPER_READ_TIMEOUT_SECONDS',
    'LOCAL_DEV_SCRAPER_MAX_RESPONSE_BYTES',
    'MAX_RETRIES',
    'RETRY_DELAY',
    'DEFAULT_SCHEDULE',
    'TIMEZONE',
    'ADMIN_EMAILS',
    'N8N_WEBHOOK_URL',
    'N8N_API_KEY',
    'BASE_DIR',
    'CONFIG_DIR',
    'DATA_DIR',
    'LOGS_DIR',
    'SITES_CONFIG_FILE',
    'validate_config',
    'LLM_ROUTER_CONFIG',
    'load_llm_router_config',
    'GOOGLE_OAUTH_CLIENT_ID',
    'GOOGLE_OAUTH_CLIENT_SECRET',
    'GOOGLE_OAUTH_REDIRECT_URI',
    'GMAIL_OAUTH_REDIRECT_URI',
    'FRONTEND_APP_URL',
]

# ========================================
# USER-LEVEL GOOGLE OAUTH 2.0 SETTINGS
# ========================================
GOOGLE_OAUTH_CLIENT_ID = os.getenv('GOOGLE_OAUTH_CLIENT_ID', '')
GOOGLE_OAUTH_CLIENT_SECRET = os.getenv('GOOGLE_OAUTH_CLIENT_SECRET', '')
GOOGLE_OAUTH_REDIRECT_URI = os.getenv(
    'GOOGLE_OAUTH_REDIRECT_URI',
    'http://localhost:8000/api/user-integrations/google_sheets/oauth/callback',
)
GMAIL_OAUTH_REDIRECT_URI = os.getenv(
    'GMAIL_OAUTH_REDIRECT_URI',
    'http://localhost:8000/api/user-integrations/gmail/oauth/callback',
)
FRONTEND_APP_URL = os.getenv('FRONTEND_APP_URL', 'http://localhost:3000')
