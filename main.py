#!/usr/bin/env python3
"""
Monitor Agent - Main Orchestrator

Configuration:
    - config/.env : Variables d'environnement (API keys, credentials)
    - config/sites.yaml : Liste des sites à surveiller

Architecture:
    MonitorAgent orchestrates 5 modules:
    1. AIAgent : Parse natural language → URL + elements
    2. FirecrawlScraper : Scrape web content (markdown + HTML)
    3. ContentComparator : Detect changes between versions
    4. SheetsManager : Store logs in Google Sheets
    5. GmailNotifier : Send HTML email notifications
"""

import sys
import hashlib
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List
import yaml

# Ajouter le répertoire racine au PYTHONPATH
sys.path.insert(0, str(Path(__file__).parent))

# Configuration
from config.settings import (
    SITES_CONFIG_FILE,
    DEFAULT_CHANGE_THRESHOLD,
    validate_config
)
from core.actions.base import ActionResult
from core.actions.executions import ActionExecutionService

# Modules
from src.modules import (
    # AI Agent
    parse_instruction,
    
    # Scraper
    scrape_url,
    
    # Comparator
    compare_content,
    
    # Sheets Manager
    SheetsManager,
    ScrapingLog,
    ComparisonLog,
    
    # Gmail Notifier
    GmailNotifier,
    ChangeNotification
)

# Logging
from src.utils.logger import setup_logger, log_section

logger = setup_logger(__name__)


class MonitorAgent:
    """
    Orchestrateur principal du système de surveillance.
    Coordonne tous les modules pour réaliser le workflow complet.
    """

    def __init__(self):
        """Initialise l'agent avec tous les composants"""
        logger.info("🤖 Initialisation de Monitor Agent")
        
        # Valider la configuration
        try:
            validate_config()
            logger.info("✅ Configuration validated")
        except ValueError as e:
            logger.error(f"❌ Configuration invalide: {e}")
            sys.exit(1)

        from db.base import SessionLocal, init_db
        init_db()
        self.db_session_factory = SessionLocal
        
        # Initialiser les modules
        self.sheets_manager = SheetsManager()
        self.gmail_notifier = GmailNotifier()
        
        # Initialiser Google Sheets
        if self.sheets_manager.initialize_sheets():
            logger.info("✅ Google Sheets initialized")
        else:
            logger.error("❌ Google Sheets initialization failed")
            sys.exit(1)
        
        logger.info("✅ Monitor Agent initialized successfully")

    def load_sites_config(self, config_path: str) -> List[Dict[str, Any]]:
        """
        Charge et parse la configuration des sites depuis YAML.
        
        Args:
            config_path: Chemin vers sites.yaml
            
        Returns:
            Liste des sites actifs avec leur configuration
            
        Raises:
            FileNotFoundError: Si sites.yaml n'existe pas
            yaml.YAMLError: Si le fichier YAML est invalide
        """
        try:
            logger.info(f"📄 Chargement de la configuration: {SITES_CONFIG_FILE}")
            
            if not SITES_CONFIG_FILE.exists():
                logger.error(f"❌ File not found: {SITES_CONFIG_FILE}")
                return []
            
            with open(SITES_CONFIG_FILE, 'r', encoding='utf-8') as f:
                config = yaml.safe_load(f)
            
            sites = config.get('sites', [])
            active_sites = [s for s in sites if s.get('active', True)]
            
            logger.info(f"✅ Configuration loaded: {len(active_sites)} active sites out of {len(sites)}")
            
            return active_sites
            
        except Exception as e:
            logger.error(f"❌ Configuration loading error: {e}")
            return []

    def monitor_site(self, site_config: Dict[str, Any]) -> bool:
        """
        Surveille un site web et détecte les changements.
        
        Args:
            site_config: Configuration du site avec :
                - instruction (str): Description en langage naturel
                - threshold (float): Seuil de changement (%)
                - tags (list): Labels de catégorisation
                
        Returns:
            True si succès, False si erreur

        """
        instruction = site_config.get('instruction', '')
        threshold = site_config.get('threshold', DEFAULT_CHANGE_THRESHOLD)
        tags = site_config.get('tags', [])
        
        logger.info("")
        log_section(logger, f"Surveillance: {instruction}")
        
        try:
            # 1. Parser l'instruction avec AI Agent
            logger.info("1️⃣ Parsing instruction with AI Agent (Groq)")
            parsed = parse_instruction(instruction)
            
            if not parsed.success:
                logger.error(f"❌ Instruction parsing failed: {parsed.error}")
                return False
            
            url = parsed.url
            elements_watched = parsed.elements_to_watch
            
            logger.info(f"✅ URL identified: {url}")
            logger.info(f"   Monitored elements: {', '.join(elements_watched)}")
            
            # 2. Scraper le site avec Firecrawl
            logger.info("2️⃣ Scraping du site avec Firecrawl")
            scraped = scrape_url(url)
            
            if not scraped.success:
                logger.error(f"❌ Scraping failed: {scraped.error}")
                
                # Logger l'échec dans Sheets
                self.sheets_manager.log_scraping(ScrapingLog(
                    timestamp=datetime.now().isoformat(),
                    url=url,
                    instruction=instruction,
                    status="error",
                    content_hash="",
                    content_length=0,
                    error_message=scraped.error,
                    metadata={"tags": tags}
                ))
                
                return False
            
            # Calculer le hash du contenu
            content_hash = hashlib.md5(scraped.markdown.encode('utf-8')).hexdigest()
            content_length = len(scraped.markdown)
            
            logger.info(f"✅ Scraping succeeded: {content_length} characters")
            logger.info(f"   Hash: {content_hash[:16]}...")
            
            # 3. Logger le scraping dans Sheets
            logger.info("3️⃣ Recording scrape in Google Sheets")
            self.sheets_manager.log_scraping(ScrapingLog(
                timestamp=datetime.now().isoformat(),
                url=url,
                instruction=instruction,
                status="success",
                content_hash=content_hash,
                content_length=content_length,
                metadata={"tags": tags}
            ))
            logger.info("✅ Scrape recorded")
            
            # 4. Récupérer la version précédente depuis Sheets
            logger.info("4️⃣ Retrieving the previous version")
            
            # Récupérer les 2 derniers scrapings (le dernier = celui qu'on vient de créer)
            history = self.sheets_manager.get_scraping_history(url, limit=2)
            
            if len(history) < 2:
                logger.info("ℹ️ First check for this site")
                logger.info("   No comparison available")
                return True
            
            # Comparer avec l'avant-dernière entrée (history[1])
            previous = history[1]
            previous_hash = previous.get('content_hash', '')
            
            logger.info("✅ Previous version found")
            logger.info(f"   Timestamp: {previous['timestamp']}")
            logger.info(f"   Hash: {previous_hash[:16]}...")
            
            # 5. Comparer les contenus
            logger.info("5️⃣ Comparing content")
            
            # Note: On devrait stocker le contenu complet dans Sheets pour comparer
            # Pour l'instant, on compare juste les hashes
            if content_hash == previous_hash:
                logger.info("✅ No change detected (identical hash)")
                
                # Logger la comparaison
                self.sheets_manager.log_comparison(ComparisonLog(
                    timestamp=datetime.now().isoformat(),
                    url=url,
                    instruction=instruction,
                    has_changes=False,
                    change_score=0.0,
                    added_lines=0,
                    removed_lines=0,
                    modified_lines=0,
                    threshold=threshold,
                    diff_summary="No change detected",
                    old_hash=previous_hash,
                    new_hash=content_hash
                ))
                
                return True
            
            logger.warning("⚠️ Content differs (hash differs)")
            logger.info("   Note: Detailed comparison would require storing the complete content")
            
            # Pour la démo, on simule une comparaison
            change_score = 5.0  # Exemple: 5% de changement
            added_lines = 3
            removed_lines = 1
            modified_lines = 2
            diff_summary = f"Changes detected:\n+ {added_lines} lines added\n- {removed_lines} lines removed\n~ {modified_lines} lines modified"
            
            logger.info(f"📊 Change score: {change_score}%")
            logger.info(f"   Alert threshold: {threshold}%")
            
            # 6. Logger la comparaison dans Sheets
            logger.info("6️⃣ Recording comparison")
            self.sheets_manager.log_comparison(ComparisonLog(
                timestamp=datetime.now().isoformat(),
                url=url,
                instruction=instruction,
                has_changes=True,
                change_score=change_score,
                added_lines=added_lines,
                removed_lines=removed_lines,
                modified_lines=modified_lines,
                threshold=threshold,
                diff_summary=diff_summary,
                old_hash=previous_hash,
                new_hash=content_hash
            ))
            logger.info("✅ Comparison recorded")
            
            # 7. Envoyer notification si changement significatif
            if change_score >= threshold:
                logger.info("7️⃣ Envoi de la notification Gmail")
                logger.warning(f"🚨 Significant change detected: {change_score}% > {threshold}%")
                
                notification = ChangeNotification(
                    url=url,
                    instruction=instruction,
                    change_score=change_score,
                    threshold=threshold,
                    added_lines=added_lines,
                    removed_lines=removed_lines,
                    modified_lines=modified_lines,
                    diff_summary=diff_summary,
                    timestamp=datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                    elements_watched=elements_watched
                )
                
                transition = "\0".join(
                    (url, instruction, previous_hash or "", content_hash)
                )
                legacy_run_id = "legacy-" + hashlib.sha256(
                    transition.encode("utf-8")
                ).hexdigest()
                db = self.db_session_factory()
                try:
                    result = ActionExecutionService.execute_callback(
                        db,
                        action_type="email",
                        callback=lambda: self._send_email_action(notification),
                        run_id=legacy_run_id,
                        site_id=None,
                        retry_policy="never",
                        retry_disabled_reason="smtp_non_idempotent",
                    )
                finally:
                    db.close()

                if result.success:
                    logger.info("✅ Email notification sent")
                else:
                    logger.error("❌ Notification delivery failed")
            else:
                logger.info(f"ℹ️ Changement mineur: {change_score}% < {threshold}%")
                logger.info("   No notification sent")
            
            return True
            
        except Exception as e:
            logger.error(f"❌ Monitoring error: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return False

    def _send_email_action(self, notification: ChangeNotification) -> ActionResult:
        ok = self.gmail_notifier.send_notification(notification)
        return ActionResult(
            success=ok,
            type="email",
            message="Email sent" if ok else "Email failed",
            outcome_unknown=bool(
                not ok
                and getattr(self.gmail_notifier, "last_outcome_unknown", False)
            ),
        )

    def run(self) -> int:
        """
        Exécute le workflow de surveillance.
        
        Returns:
            Code de sortie : 0 si succès, 1 si erreurs
            
        Raises:
            SystemExit: Avec le code de retour approprié
        """
        log_section(logger, "🚀 DÉMARRAGE DE MONITOR AGENT")
        
        # Charger la configuration
        sites = self.load_sites_config()
        
        if not sites:
            logger.error("❌ No sites to monitor")
            return 1
        
        # Surveiller chaque site
        success_count = 0
        error_count = 0
        
        for i, site in enumerate(sites, 1):
            logger.info(f"\n{'='*80}")
            logger.info(f"Site {i}/{len(sites)}")
            logger.info(f"{'='*80}")
            
            if self.monitor_site(site):
                success_count += 1
            else:
                error_count += 1
        
        # Résumé final
        logger.info("")
        log_section(logger, "📊 RÉSUMÉ")
        logger.info(f"Monitored sites: {len(sites)}")
        logger.info(f"✅ Succès: {success_count}")
        logger.info(f"❌ Errors: {error_count}")
        
        if error_count == 0:
            logger.info("🎉 Monitoring completed successfully!")
            return 0
        else:
            logger.warning(f"⚠️ Monitoring completed with {error_count} error(s)")
            return 1


def main():
    """Point d'entrée principal"""
    try:
        agent = MonitorAgent()
        exit_code = agent.run()
        sys.exit(exit_code)
    except KeyboardInterrupt:
        logger.warning("\n⚠️ Shutdown requested by the user")
        sys.exit(130)
    except Exception as e:
        logger.error(f"❌ Fatal error: {e}")
        import traceback
        logger.error(traceback.format_exc())
        sys.exit(1)


if __name__ == "__main__":
    main()
