"""
Module AI Agent avec CrewAI et Groq
Parse les instructions en langage naturel et extrait les informations nécessaires
"""

from typing import Callable, Dict, Optional, List
from dataclasses import dataclass
import json
import re
from groq import Groq
from openai import OpenAI

from config import settings
from src.utils import setup_logger, normalize_url, is_valid_url
from src.modules.firecrawl_scraper import FirecrawlScraper


logger = setup_logger(__name__)


_EXPLICIT_SCHEME_URL_RE = re.compile(
    r"(?<![@\w])(https?://[a-z0-9-]+(?:\.[a-z0-9-]+)*(?::\d+)?(?:[/?#][^\s]*)?)",
    re.IGNORECASE,
)
_EXPLICIT_SCHEMELESS_URL_RE = re.compile(
    r"(?<![@\w./-])((?:(?:localhost|127(?:\.\d+){3}|0\.0\.0\.0)(?::\d+)?|[a-z0-9-]+:\d+|(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?::\d+)?)(?:[/?#][^\s]*)?)",
    re.IGNORECASE,
)
_NON_DOMAIN_FILE_TLDS = {"html", "htm", "json", "xml", "csv", "txt", "pdf", "png", "jpg", "jpeg", "webp", "svg", "css", "js"}


def _explicit_url(instruction: str) -> Optional[str]:
    """Extract a URL/domain supplied by the user instead of guessing one."""
    if not instruction:
        return None

    scheme_match = _EXPLICIT_SCHEME_URL_RE.search(instruction)
    if scheme_match:
        candidate = scheme_match.group(1).rstrip(".,!?;:)]}>\"'")
        return normalize_url(candidate)

    for match in _EXPLICIT_SCHEMELESS_URL_RE.finditer(instruction):
        candidate = match.group(1).rstrip(".,!?;:)]}>\"'")
        host_part = candidate.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if ":" not in host_part and "." in host_part:
            tld = host_part.rsplit(".", 1)[-1].lower()
            if tld in _NON_DOMAIN_FILE_TLDS:
                continue
        return normalize_url(candidate)

    return None


@dataclass
class ParsedInstruction:
    """Résultat du parsing d'une instruction"""
    url: str
    elements_to_watch: List[str]
    description: str
    keywords: List[str]
    success: bool
    raw_instruction: str
    error: Optional[str] = None
    focus: str = ""


class AIAgent:
    """
    Agent IA utilisant Groq pour interpréter les instructions en langage naturel
    Identifie les URLs à surveiller et les éléments importants
    """
    
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        """
        Initialise l'agent IA
        
        Args:
            api_key: Clé API Groq (utilise settings si non fourni)
            model: Modèle à utiliser (utilise settings si non fourni)
        """
        self.api_key = api_key or settings.GROQ_API_KEY
        self.model = model or settings.GROQ_MODEL
        
        if not self.api_key and not settings.OLLAMA_ENABLED:
            raise ValueError("Configure GROQ_API_KEY or enable OLLAMA_ENABLED in config/.env")

        self.client = Groq(api_key=self.api_key) if self.api_key else None
        self.ollama_client = (
            OpenAI(
                base_url=settings.OLLAMA_BASE_URL,
                api_key="ollama",
                timeout=settings.OLLAMA_TIMEOUT_SECONDS,
            )
            if settings.OLLAMA_ENABLED
            else None
        )
        self.search_candidates: Optional[Callable[[str], List[Dict[str, str]]]] = None
        logger.info(f"AI agent initialized with model: {self.model}")
    
    def parse_instruction(self, instruction: str) -> ParsedInstruction:
        """
        Parse une instruction en langage naturel et extrait les informations
        
        Args:
            instruction: Instruction en français (ex: "surveille les prix sur Zalando")
            
        Returns:
            ParsedInstruction avec URL et éléments à surveiller
        """
        logger.info("Parsing monitor instruction")
        
        explicit_url = _explicit_url(instruction)
        deterministic_url = explicit_url
        # Créer le prompt pour l'agent IA
        prompt = self._create_prompt(instruction)
        
        try:
            # Appel à l'API Groq
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {
                        "role": "system",
                        "content": """You are an expert assistant for analyzing website monitoring instructions.
Your task is to extract:
1. The exact URL of the site to monitor
2. The specific elements to monitor (prices, features, articles, etc.)
3. Relevant keywords

Respond ONLY with valid JSON and no additional text."""
                    },
                    {
                        "role": "user",
                        "content": prompt
                    }
                ],
                temperature=0.1,
                max_tokens=2000,
                reasoning_effort="low",
            )
            
            # Extraire la réponse
            content = response.choices[0].message.content.strip()
            logger.debug("Received AI response for instruction parsing")
            if not content:
                if deterministic_url:
                    logger.warning(
                        "Groq returned no visible content; using deterministic URL resolution for %s",
                        deterministic_url,
                    )
                    return self._deterministic_result(instruction, deterministic_url)
                finish_reason = getattr(response.choices[0], "finish_reason", "unknown")
                raise ValueError(
                    f"Groq returned an empty response (finish_reason={finish_reason}). "
                    "Increase the model completion budget or check the Groq account limits."
                )
            
            # Parser le JSON
            # Nettoyer la réponse si elle contient des balises markdown
            if content.startswith("```"):
                content = content.split("```")[1]
                if content.startswith("json"):
                    content = content[4:]
                content = content.strip()
            
            parsed_data = json.loads(content)
            
            # Explicit URLs are trusted as the user's chosen target. Otherwise,
            # replace any model-invented URL with a URL returned by search.
            url = explicit_url or parsed_data.get("url", "")
            if not explicit_url and self.search_candidates is not None:
                candidates = self.search_candidates(instruction)
                url = self._select_search_candidate(instruction, candidates)
                if not url:
                    return ParsedInstruction(
                        url="",
                        elements_to_watch=[],
                        description=parsed_data.get("description", instruction),
                        keywords=parsed_data.get("keywords", []),
                        success=False,
                        raw_instruction=instruction,
                        error="No usable real page was found for this request. Add a direct URL or refine the site/product description.",
                    )
            if url:
                url = normalize_url(url)
                if not is_valid_url(url):
                    logger.warning("Rejected invalid extracted URL")
                    return ParsedInstruction(
                        url="",
                        elements_to_watch=[],
                        description="",
                        keywords=[],
                        success=False,
                        raw_instruction=instruction,
                        error="URL invalide"
                    )
            else:
                logger.error("No URL extracted from instruction")
                return ParsedInstruction(
                    url="",
                    elements_to_watch=[],
                    description="",
                    keywords=[],
                    success=False,
                    raw_instruction=instruction,
                    error="No URL found in instruction"
                )
            
            # Construire le résultat
            result = ParsedInstruction(
                url=url,
                elements_to_watch=parsed_data.get("elements_to_watch", []),
                description=parsed_data.get("description", instruction),
                keywords=parsed_data.get("keywords", []),
                focus=parsed_data.get("focus", ""),
                success=True,
                raw_instruction=instruction
            )
            
            logger.info("Instruction parsed successfully")
            logger.debug(f"Tracked elements: {result.elements_to_watch}")
            
            return result
            
        except json.JSONDecodeError as e:
            logger.error("LLM response JSON parsing failed")
            fallback = self._parse_with_ollama(instruction, prompt, deterministic_url)
            if fallback is not None:
                return fallback
            return ParsedInstruction(
                url="",
                elements_to_watch=[],
                description="",
                keywords=[],
                success=False,
                raw_instruction=instruction,
                error=f"JSON parsing error: {str(e)}"
            )
        
        except Exception as e:
            logger.error("Instruction parsing failed")
            fallback = self._parse_with_ollama(instruction, prompt, deterministic_url)
            if fallback is not None:
                return fallback
            return ParsedInstruction(
                url="",
                elements_to_watch=[],
                description="",
                keywords=[],
                success=False,
                raw_instruction=instruction,
                error=str(e)
            )

    def _select_search_candidate(
        self,
        instruction: str,
        candidates: List[Dict[str, str]],
    ) -> Optional[str]:
        if not candidates:
            return None
        if any(term in instruction.lower() for term in ("stock price", "share price", "current price", "quote")):
            current_pages = [
                item for item in candidates
                if "/history" not in item.get("url", "").lower()
            ]
            if current_pages:
                candidates = current_pages
        candidate_text = "\n".join(
            f"{index + 1}. {item['url']} | {item.get('title', '')} | {item.get('description', '')}"
            for index, item in enumerate(candidates)
        )
        prompt = (
            "Choose the single best real webpage for this monitoring request. "
            "Return only JSON in the form {\"url\":\"...\"}. The URL must be copied "
            "exactly from the candidates; never invent or modify a URL.\n\n"
            f"Request: {instruction}\nCandidates:\n{candidate_text}"
        )
        for client, model, provider in (
            (self.client, self.model, "Groq"),
            (self.ollama_client, settings.OLLAMA_MODEL, "Ollama"),
        ):
            if client is None:
                continue
            try:
                response = client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0,
                    max_tokens=200,
                    **({"reasoning_effort": "low"} if provider == "Groq" else {}),
                )
                content = (response.choices[0].message.content or "").strip()
                if content.startswith("```"):
                    content = content.split("```")[1].removeprefix("json").strip()
                selected = normalize_url(json.loads(content).get("url", ""))
                if selected in {item["url"] for item in candidates}:
                    return selected
                logger.warning("%s selected a URL outside the search candidates", provider)
            except Exception as e:
                logger.exception("%s search-result selection failed", provider)
        return None

    def _parse_with_ollama(
        self,
        instruction: str,
        prompt: str,
        deterministic_url: Optional[str],
    ) -> Optional[ParsedInstruction]:
        if self.ollama_client is None:
            return None
        try:
            response = self.ollama_client.chat.completions.create(
                model=settings.OLLAMA_MODEL,
                messages=[
                    {"role": "system", "content": "Return only valid JSON. Do not explain."},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.1,
                max_tokens=1200,
            )
            content = (response.choices[0].message.content or "").strip()
            content = re.sub(r"<think>.*?</think>\s*", "", content, flags=re.DOTALL).strip()
            if not content:
                raise ValueError("Ollama returned an empty response")
            if content.startswith("```"):
                content = content.split("```")[1].removeprefix("json").strip()
            parsed_data = json.loads(content)
            url = deterministic_url or parsed_data.get("url", "")
            if not deterministic_url and self.search_candidates is not None:
                url = self._select_search_candidate(
                    instruction,
                    self.search_candidates(instruction),
                )
            if not url or not is_valid_url(normalize_url(url)):
                return None
            return ParsedInstruction(
                url=normalize_url(url),
                elements_to_watch=parsed_data.get("elements_to_watch", []),
                description=parsed_data.get("description", instruction),
                keywords=parsed_data.get("keywords", []),
                success=True,
                raw_instruction=instruction,
                focus=parsed_data.get("focus", ""),
            )
        except Exception as e:
            logger.error("Ollama fallback failed for instruction parsing")
            return None

    def _deterministic_result(self, instruction: str, url: str) -> ParsedInstruction:
        lower = instruction.lower()
        if any(term in lower for term in ("stock price", "share price", "ticker")):
            elements = ["stock price"]
            focus = "stock_price"
        elif any(term in lower for term in ("quantity", "quantities", "how many", "number of", "units", "remaining", "left")):
            elements = ["quantity"]
            focus = "quantity"
        elif any(term in lower for term in ("availability", "in stock", "out of stock", "stock")):
            elements = ["availability"]
            focus = "availability"
        elif any(term in lower for term in ("price", "prices", "prix")):
            elements = ["price"]
            focus = "price"
        else:
            elements = []
            focus = "full_page"
        return ParsedInstruction(
            url=url,
            elements_to_watch=elements,
            description=instruction,
            keywords=elements,
            success=True,
            raw_instruction=instruction,
            focus=focus,
        )
    
    def _create_prompt(self, instruction: str) -> str:
        """
        Crée le prompt pour l'agent IA
        
        Args:
            instruction: Instruction utilisateur
            
        Returns:
            Prompt formaté
        """
        return f"""Analyze this website monitoring instruction and extract the information as JSON:

Instruction: "{instruction}"

Return JSON with exactly this structure:
{{
    "url": "Complete URL of the site to monitor (e.g. https://www.example.com/page)",
    "elements_to_watch": ["list", "of", "elements", "to", "monitor"],
    "description": "Clear description of what should be monitored",
    "keywords": ["relevant", "keywords"],
    "focus": "price, stock_price, availability, quantity, or full_page"
}}

Examples:
- "monitor prices on Zalando" → url: "https://www.zalando.fr", elements: ["prices", "promotions"]
- "monitor TechCorp's pricing page" → url: "https://techcorp.com/pricing", elements: ["prices", "plans", "pricing"]
- "track new ProductY features" → url: "https://producty.com/features", elements: ["features", "new releases"]

Important:
- The URL must be complete and valid
- Do not guess a domain. If no reliable domain or page can be inferred, return an empty URL
- elements_to_watch must be specific and relevant
- For a request about a price, stock price, availability, or quantity, focus must be the requested value, not full_page
- Use full_page only when the user explicitly asks to monitor the entire page

JSON:"""
    
    def validate_url(self, url: str) -> bool:
        """
        Valide si une URL est accessible
        
        Args:
            url: URL à valider
            
        Returns:
            True si l'URL est valide et accessible
        """
        if not is_valid_url(url):
            return False
        
        # On pourrait ajouter une vérification HTTP ici
        # mais on la garde simple pour l'instant
        return True


# Fonction de commodité
def parse_instruction(instruction: str) -> ParsedInstruction:
    """
    Fonction utilitaire pour parser une instruction rapidement
    
    Args:
        instruction: Instruction en langage naturel
        
    Returns:
        ParsedInstruction
    """
    agent = AIAgent()
    agent.search_candidates = FirecrawlScraper().search
    return agent.parse_instruction(instruction)


__all__ = [
    'AIAgent',
    'ParsedInstruction',
    'parse_instruction',
]
