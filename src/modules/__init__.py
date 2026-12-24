"""
Module principal contenant tous les composants de Monitor Agent
"""

# Firecrawl Scraper
from .firecrawl_scraper import (
    FirecrawlScraper,
    ScrapedContent,
    scrape_url as _firecrawl_scrape_url,
)
from .local_scraper import LocalDevScraper, is_local_dev_target
from src.utils import normalize_url


def scrape_url(url: str) -> ScrapedContent:
    """Route explicitly allowlisted local dev URLs to LocalDevScraper; all others to Firecrawl."""
    normalized = normalize_url(url) if isinstance(url, str) else url
    if isinstance(normalized, str) and is_local_dev_target(normalized):
        return LocalDevScraper().scrape(normalized)
    return _firecrawl_scrape_url(url)

# AI Agent
from .ai_agent import (
    AIAgent,
    ParsedInstruction,
    parse_instruction
)

# Content Comparator
from .content_comparator import (
    ContentComparator,
    ComparisonResult,
    compare_content
)
from .focused_content import focus_content, has_requested_signal

# Sheets Manager
from .sheets_manager import (
    SheetsManager,
    ScrapingLog,
    ComparisonLog,
    create_sheets_manager,
    log_scraping_result,
    log_comparison_result
)

# Gmail Notifier
from .gmail_notifier import (
    GmailNotifier,
    ChangeNotification,
    send_change_notification
)

__all__ = [
    # Scraper
    'FirecrawlScraper',
    'LocalDevScraper',
    'ScrapedContent',
    'scrape_url',
    
    # AI Agent
    'AIAgent',
    'ParsedInstruction',
    'parse_instruction',
    
    # Comparator
    'ContentComparator',
    'ComparisonResult',
    'compare_content',
    'focus_content',
    'has_requested_signal',
    
    # Sheets Manager
    'SheetsManager',
    'ScrapingLog',
    'ComparisonLog',
    'create_sheets_manager',
    'log_scraping_result',
    'log_comparison_result',
    
    # Gmail Notifier
    'GmailNotifier',
    'ChangeNotification',
    'send_change_notification',
]
