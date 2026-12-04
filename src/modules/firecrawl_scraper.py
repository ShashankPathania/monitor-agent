"""
Module de scraping avec Firecrawl
Gère l'extraction de contenu de sites web, y compris JavaScript-heavy
"""

import json
import time
from typing import Dict, Optional, Any, List
from dataclasses import dataclass
from firecrawl import FirecrawlApp
import requests
from firecrawl.v2.utils.http_client import HttpClient, version as firecrawl_sdk_version

from config import settings
from core.security.outbound import OutboundRequestError, validate_public_url
from src.utils import setup_logger, normalize_url, is_valid_url


logger = setup_logger(__name__)


class FirecrawlResourceLimitError(Exception):
    """Raised when a Firecrawl response exceeds a configured local resource limit."""


class _BoundedFirecrawlHttpClient(HttpClient):
    """Stream Firecrawl API responses so their decoded body is capped before JSON parsing."""

    def __init__(
        self,
        api_key: Optional[str],
        api_url: str,
        max_response_bytes: int,
        timeout_seconds: float,
    ):
        super().__init__(api_key, api_url)
        if max_response_bytes <= 0 or timeout_seconds <= 0:
            raise ValueError("Firecrawl response limits and timeout must be positive")
        self.max_response_bytes = max_response_bytes
        self.timeout_seconds = timeout_seconds

    def post(
        self,
        endpoint: str,
        data: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
        retries: int = 3,
        backoff_factor: float = 0.5,
    ) -> requests.Response:
        request_headers = headers or self._prepare_headers()
        request_data = dict(data)
        request_data.setdefault("origin", f"python-sdk@{firecrawl_sdk_version}")
        request_timeout = timeout or self.timeout_seconds
        url = self._build_url(endpoint)
        last_exception = None

        for attempt in range(retries):
            response = None
            try:
                response = requests.post(
                    url,
                    headers=request_headers,
                    json=request_data,
                    timeout=(request_timeout, request_timeout),
                    stream=True,
                )
                if response.status_code == 502 and attempt < retries - 1:
                    response.close()
                    time.sleep(backoff_factor * (2 ** attempt))
                    continue
                self._read_bounded_response(response)
                return response
            except FirecrawlResourceLimitError:
                if response is not None:
                    response.close()
                raise
            except requests.RequestException as exc:
                if response is not None:
                    response.close()
                last_exception = exc
                if attempt == retries - 1:
                    raise
                time.sleep(backoff_factor * (2 ** attempt))

        raise last_exception or RuntimeError("Firecrawl request did not complete")

    def _read_bounded_response(self, response: requests.Response) -> None:
        content_length = response.headers.get("Content-Length")
        if content_length is not None:
            try:
                if int(content_length) > self.max_response_bytes:
                    raise FirecrawlResourceLimitError(
                        "Firecrawl API response exceeded the configured size limit"
                    )
            except ValueError:
                pass

        body = bytearray()
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            if len(body) + len(chunk) > self.max_response_bytes:
                raise FirecrawlResourceLimitError(
                    "Firecrawl API response exceeded the configured size limit"
                )
            body.extend(chunk)
        response._content = bytes(body)
        response._content_consumed = True
        response.close()


@dataclass
class ScrapedContent:
    """Représente le contenu scrapé d'une page"""
    url: str
    markdown: str
    html: str
    metadata: Dict[str, Any]
    timestamp: float
    success: bool
    error: Optional[str] = None


class FirecrawlScraper:
    """
    Scraper utilisant Firecrawl pour extraire le contenu de sites web
    Supporte les sites JavaScript lourds et retourne du contenu propre
    """
    
    def __init__(self, api_key: Optional[str] = None):
        """
        Initialise le scraper Firecrawl
        
        Args:
            api_key: Clé API Firecrawl (utilise settings si non fourni)
        """
        self.api_key = api_key or settings.FIRECRAWL_API_KEY
        
        if not self.api_key:
            raise ValueError("Firecrawl API key manquante. Configurez FIRECRAWL_API_KEY dans .env")
        
        self.client = FirecrawlApp(api_key=self.api_key)
        self.client._v2_client.http_client = _BoundedFirecrawlHttpClient(
            api_key=self.api_key,
            api_url=self.client.api_url,
            max_response_bytes=settings.FIRECRAWL_MAX_RESPONSE_BYTES,
            timeout_seconds=settings.FIRECRAWL_HTTP_TIMEOUT_SECONDS,
        )
        logger.info("Firecrawl scraper initialized")
    
    def scrape(
        self, 
        url: str, 
        retry: bool = True,
        formats: list = None
    ) -> ScrapedContent:
        """
        Scrape une URL et retourne le contenu
        
        Args:
            url: URL à scraper
            retry: Réessayer en cas d'échec
            formats: Liste des formats à extraire (défaut: ['markdown', 'html'])
            
        Returns:
            ScrapedContent avec le contenu extrait
        """
        # Normaliser et valider l'URL
        url = normalize_url(url)
        if not is_valid_url(url):
            logger.warning("Scraping target rejected (invalid_url)")
            return ScrapedContent(
                url=url,
                markdown="",
                html="",
                metadata={},
                timestamp=time.time(),
                success=False,
                error="URL invalide"
            )

        try:
            validate_public_url(url)
        except OutboundRequestError as exc:
            logger.warning("Scraping target rejected (%s)", exc.code)
            return ScrapedContent(
                url=url,
                markdown="",
                html="",
                metadata={},
                timestamp=time.time(),
                success=False,
                error=f"Scraping target rejected ({exc.code})",
            )
    
        logger.info("Submitting validated target to Firecrawl")
        
        # Formats par défaut
        if formats is None:
            formats = ['markdown', 'html']
        
        # Tenter le scraping avec retry
        max_attempts = settings.MAX_RETRIES if retry else 1
        
        for attempt in range(1, max_attempts + 1):
            try:
                scrape_params = dict(
                    url=url,
                    formats=formats,
                    only_main_content=True,
                    wait_for=2000,
                    timeout=settings.FIRECRAWL_PAGE_TIMEOUT_MS,
                    max_age=0,
                )
                result = self.client.scrape(**scrape_params)
                if hasattr(result, 'markdown'):
                    markdown_content = result.markdown or ''
                    html_content = result.html or ''
                    metadata = result.metadata if hasattr(result, 'metadata') else {}
                else:
                    markdown_content = result.get('markdown', '')
                    html_content = result.get('html', '')
                    metadata = result.get('metadata', {})
                markdown_content = markdown_content or ''
                html_content = html_content or ''
                if not isinstance(markdown_content, str) or not isinstance(html_content, str):
                    raise FirecrawlResourceLimitError("Firecrawl returned invalid content fields")
                if (
                    len(markdown_content) > settings.FIRECRAWL_MAX_CONTENT_BYTES
                    or len(html_content) > settings.FIRECRAWL_MAX_CONTENT_BYTES
                ):
                    raise FirecrawlResourceLimitError(
                        "Firecrawl content exceeded the configured size limit"
                    )
                content_bytes = len(markdown_content.encode("utf-8")) + len(html_content.encode("utf-8"))
                if content_bytes > settings.FIRECRAWL_MAX_CONTENT_BYTES:
                    raise FirecrawlResourceLimitError(
                        "Firecrawl content exceeded the configured size limit"
                    )
                metadata = self._metadata_dict(metadata)
                encoded_metadata = json.dumps(metadata, ensure_ascii=False, default=str)
                if (
                    len(encoded_metadata) > settings.FIRECRAWL_MAX_METADATA_BYTES
                    or len(encoded_metadata.encode("utf-8")) > settings.FIRECRAWL_MAX_METADATA_BYTES
                ):
                    raise FirecrawlResourceLimitError(
                        "Firecrawl metadata exceeded the configured size limit"
                    )
                logger.info(f"Scraping succeeded: {len(markdown_content)} characters extracted")
                return ScrapedContent(
                    url=url,
                    markdown=markdown_content,
                    html=html_content,
                    metadata=metadata,
                    timestamp=time.time(),
                    success=True
                )
            except FirecrawlResourceLimitError as exc:
                logger.warning("Firecrawl response exceeded a configured resource limit")
                return ScrapedContent(
                    url=url,
                    markdown="",
                    html="",
                    metadata={},
                    timestamp=time.time(),
                    success=False,
                    error=str(exc),
                )
            except Exception:
                logger.warning("Firecrawl scrape attempt %d/%d failed", attempt, max_attempts)
                if attempt < max_attempts:
                    wait_time = settings.RETRY_DELAY * attempt
                    logger.info(f"Retrying in {wait_time}s...")
                    time.sleep(wait_time)
                else:
                    logger.error(f"Scraping failed after {max_attempts} attempts")
                    return ScrapedContent(
                        url=url,
                        markdown="",
                        html="",
                        metadata={},
                        timestamp=time.time(),
                        success=False,
                        error="Firecrawl request failed"
                    )

    def search(self, query: str, limit: int = 5) -> List[Dict[str, str]]:
        """Return real search results that can be used for URL discovery."""
        logger.info("Searching Firecrawl for monitor target: %s", query)
        try:
            bounded_limit = min(max(int(limit), 1), settings.FIRECRAWL_MAX_SEARCH_RESULTS)
            result = self.client.search(
                query,
                limit=bounded_limit,
                timeout=settings.FIRECRAWL_PAGE_TIMEOUT_MS,
            )
            if isinstance(result, dict):
                documents = result.get("data", result.get("web", []))
            else:
                documents = getattr(result, "web", None)
                if documents is None:
                    documents = getattr(result, "data", [])
            documents = documents or []
            candidates: List[Dict[str, str]] = []
            for document in documents[:bounded_limit]:
                if isinstance(document, dict):
                    url = document.get("url", "")
                    title = document.get("title", "")
                    description = document.get("description", "")
                else:
                    url = getattr(document, "url", "")
                    title = getattr(document, "title", "")
                    description = getattr(document, "description", "")
                normalized_url = normalize_url(url) if url else ""
                if normalized_url and is_valid_url(normalized_url):
                    try:
                        validate_public_url(normalized_url)
                    except OutboundRequestError:
                        continue
                    candidates.append({
                        "url": normalized_url,
                        "title": str(title or ""),
                        "description": str(description or ""),
                    })
            logger.info("Firecrawl returned %d usable search candidates", len(candidates))
            return candidates
        except Exception:
            logger.warning("Firecrawl search failed")
            return []
    
    def scrape_multiple(self, urls: list) -> list[ScrapedContent]:
        """
        Scrape plusieurs URLs séquentiellement
        
        Args:
            urls: Liste d'URLs à scraper
            
        Returns:
            Liste de ScrapedContent
        """
        if len(urls) > settings.FIRECRAWL_MAX_BATCH_URLS:
            raise ValueError("URL batch exceeds the configured Firecrawl limit")
        logger.info(f"Scraping {len(urls)} URLs...")
        results = []
        
        for i, url in enumerate(urls, 1):
            logger.info(f"[{i}/{len(urls)}] Processing target")
            result = self.scrape(url)
            results.append(result)
            
            # Pause entre les requêtes pour éviter le rate limiting
            if i < len(urls):
                time.sleep(1)
        
        successful = sum(1 for r in results if r.success)
        logger.info(f"Scraping completed: {successful}/{len(urls)} succeeded")
        
        return results

    @staticmethod
    def _metadata_dict(metadata: Any) -> Dict[str, Any]:
        if metadata is None:
            return {}
        if isinstance(metadata, dict):
            return metadata
        model_dump = getattr(metadata, "model_dump", None)
        if callable(model_dump):
            converted = model_dump()
            if isinstance(converted, dict):
                return converted
        legacy_dict = getattr(metadata, "dict", None)
        if callable(legacy_dict):
            converted = legacy_dict()
            if isinstance(converted, dict):
                return converted
        raise FirecrawlResourceLimitError("Firecrawl returned invalid metadata")
    
    def get_content_hash(self, content: ScrapedContent) -> str:
        """
        Génère un hash du contenu pour détection rapide de changements
        
        Args:
            content: Contenu scrapé
            
        Returns:
            Hash MD5 du contenu markdown
        """
        import hashlib
        return hashlib.md5(content.markdown.encode()).hexdigest()


# Fonction de commodité pour usage rapide
def scrape_url(url: str) -> ScrapedContent:
    """
    Fonction utilitaire pour scraper une URL rapidement
    
    Args:
        url: URL à scraper
        
    Returns:
        ScrapedContent
    """
    scraper = FirecrawlScraper()
    return scraper.scrape(url)


__all__ = [
    'FirecrawlScraper',
    'ScrapedContent',
    'scrape_url',
]
