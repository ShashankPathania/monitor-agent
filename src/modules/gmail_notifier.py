"""
Module de notifications Gmail pour Monitor Agent
Envoie des emails HTML avec résumés des changements détectés
"""

from dataclasses import dataclass
from datetime import datetime
from html import escape as html_escape
import re
from typing import List, Optional, Dict, Any
from urllib.parse import quote, urlsplit
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email import encoders

# Configuration
from config.settings import (
    GMAIL_SENDER_EMAIL,
    GMAIL_RECIPIENT_EMAIL,
    GMAIL_APP_PASSWORD
)

# Logging
from src.utils.logger import setup_logger

logger = setup_logger(__name__)


@dataclass
class ChangeNotification:
    """Modèle pour une notification de changement"""
    url: str
    instruction: str
    change_score: float
    threshold: float
    added_lines: int
    removed_lines: int
    modified_lines: int
    diff_summary: str
    timestamp: str
    elements_watched: List[str]
    metric_type: str = "content"
    metric_value: Optional[float] = None
    metric_label: str = "Content change"


class GmailNotifier:
    """
    Gestionnaire de notifications Gmail
    
    Envoie des emails HTML formatés avec :
    - Summary of detected changes
    - Change score versus threshold
    - Détails des modifications
    - Lien vers le site surveillé
    """

    def __init__(self, sender_email: Optional[str] = None, recipient_email: Optional[str] = None):
        """
        Initialise le notifier Gmail
        
        Args:
            sender_email: Email expéditeur (optionnel)
            recipient_email: Email destinataire (optionnel)
        """
        self.sender_email = sender_email or GMAIL_SENDER_EMAIL
        self.recipient_email = recipient_email or GMAIL_RECIPIENT_EMAIL
        self.last_outcome_unknown = False
        
        logger.info(f"📧 Gmail notifier initialized")
        logger.info(f"   From: {self.sender_email}")
        logger.info(f"   To: {self.recipient_email}")

    @staticmethod
    def _safe_link_url(url: str) -> Optional[str]:
        if "\\" in url or any(ord(char) < 0x20 or ord(char) == 0x7F for char in url):
            return None
        if re.search(r"%(?![0-9A-Fa-f]{2})", url):
            return None

        try:
            parsed_url = urlsplit(url)
            port = parsed_url.port
            if parsed_url.scheme.lower() not in {"http", "https"} or not parsed_url.hostname:
                return None
            if parsed_url.username is not None or parsed_url.password is not None:
                return None
            if port is not None and not 0 <= port <= 65535:
                return None
        except ValueError:
            return None

        return quote(url, safe=":/?#[]@!$&'()*+,;=%")

    def _create_html_template(self, notification: ChangeNotification) -> str:
        """
        Crée un template HTML pour l'email
        
        Args:
            notification: Données de notification
            
        Returns:
            HTML formaté
        """
        # Déterminer la couleur selon le score
        if notification.change_score >= notification.threshold * 5:
            badge_color = "#dc3545"  # Rouge (changement majeur)
            badge_text = "MAJOR CHANGE"
        elif notification.change_score >= notification.threshold * 2:
            badge_color = "#fd7e14"  # Orange (changement important)
            badge_text = "SIGNIFICANT CHANGE"
        else:
            badge_color = "#28a745"  # Vert (changement mineur)
            badge_text = "CHANGE DETECTED"

        instruction_html = html_escape(notification.instruction, quote=True)
        url_text_html = html_escape(notification.url, quote=True)
        safe_url = self._safe_link_url(notification.url)
        if safe_url:
            url_html = (
                f'<a href="{html_escape(safe_url, quote=True)}" '
                f'style="color: #667eea; text-decoration: none; word-break: break-all;">'
                f'{url_text_html}</a>'
            )
        else:
            url_html = url_text_html

        elements_html = "".join(
            f'<span style="background-color: #e7f3ff; color: #0066cc; padding: 5px 12px; '
            f'border-radius: 15px; font-size: 13px; display: inline-block;">'
            f'{html_escape(element, quote=True)}</span>'
            for element in notification.elements_watched
        )
        metric_label_html = html_escape(notification.metric_label, quote=True)
        metric_text_html = html_escape(self._metric_text(notification), quote=True)
        threshold_text_html = html_escape(self._threshold_text(notification), quote=True)
        added_lines_html = html_escape(str(notification.added_lines), quote=True)
        removed_lines_html = html_escape(str(notification.removed_lines), quote=True)
        modified_lines_html = html_escape(str(notification.modified_lines), quote=True)
        diff_summary_html = html_escape(notification.diff_summary, quote=True)
        timestamp_html = html_escape(notification.timestamp, quote=True)
        score_width = max(0, min(notification.change_score, 100))

        html = f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Change detected</title>
</head>
<body style="font-family: Arial, sans-serif; line-height: 1.6; color: #333; max-width: 600px; margin: 0 auto; padding: 20px;">
    
    <!-- Header -->
    <div style="background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); color: white; padding: 30px; border-radius: 10px 10px 0 0; text-align: center;">
        <h1 style="margin: 0; font-size: 28px;">🔍 Monitor Agent</h1>
        <p style="margin: 10px 0 0 0; font-size: 14px; opacity: 0.9;">Website monitoring</p>
    </div>
    
    <!-- Badge Status -->
    <div style="background-color: {badge_color}; color: white; padding: 15px; text-align: center; font-weight: bold; font-size: 16px;">
        {badge_text}
    </div>
    
    <!-- Content -->
    <div style="background-color: #f8f9fa; padding: 30px; border-radius: 0 0 10px 10px; border: 1px solid #dee2e6;">
        
        <!-- Instruction -->
        <div style="background-color: white; padding: 20px; border-radius: 8px; margin-bottom: 20px; border-left: 4px solid #667eea;">
            <h2 style="margin: 0 0 10px 0; color: #667eea; font-size: 18px;">📋 Instruction</h2>
            <p style="margin: 0; font-size: 16px; font-weight: 500;">{instruction_html}</p>
        </div>
        
        <!-- URL -->
        <div style="background-color: white; padding: 20px; border-radius: 8px; margin-bottom: 20px;">
            <h3 style="margin: 0 0 10px 0; color: #495057; font-size: 16px;">🌐 Monitored site</h3>
            {url_html}
        </div>
        
        <!-- Monitored elements -->
        <div style="background-color: white; padding: 20px; border-radius: 8px; margin-bottom: 20px;">
            <h3 style="margin: 0 0 10px 0; color: #495057; font-size: 16px;">👁️ Monitored elements</h3>
            <div style="display: flex; flex-wrap: wrap; gap: 8px;">
                {elements_html}
            </div>
        </div>
        
        <!-- Statistiques -->
        <div style="background-color: white; padding: 20px; border-radius: 8px; margin-bottom: 20px;">
            <h3 style="margin: 0 0 15px 0; color: #495057; font-size: 16px;">📊 Statistics</h3>
            
            <div style="margin-bottom: 15px;">
                <div style="display: flex; justify-content: space-between; margin-bottom: 5px;">
                    <span style="font-weight: 500;">{metric_label_html}</span>
                    <span style="font-weight: bold; color: {badge_color};">{metric_text_html}</span>
                </div>
                <div style="background-color: #e9ecef; height: 8px; border-radius: 4px; overflow: hidden;">
                    <div style="background-color: {badge_color}; height: 100%; width: {score_width}%; transition: width 0.3s;"></div>
                </div>
                <div style="font-size: 12px; color: #6c757d; margin-top: 3px;">
                    {threshold_text_html}
                </div>
            </div>
            
            <table style="width: 100%; border-collapse: collapse;">
                <tr>
                    <td style="padding: 8px 0; border-bottom: 1px solid #dee2e6;">
                        <span style="color: #28a745;">✚</span> Lines added
                    </td>
                    <td style="padding: 8px 0; border-bottom: 1px solid #dee2e6; text-align: right; font-weight: bold;">
                        {added_lines_html}
                    </td>
                </tr>
                <tr>
                    <td style="padding: 8px 0; border-bottom: 1px solid #dee2e6;">
                        <span style="color: #dc3545;">✖</span> Lines removed
                    </td>
                    <td style="padding: 8px 0; border-bottom: 1px solid #dee2e6; text-align: right; font-weight: bold;">
                        {removed_lines_html}
                    </td>
                </tr>
                <tr>
                    <td style="padding: 8px 0;">
                        <span style="color: #fd7e14;">✎</span> Lines modified
                    </td>
                    <td style="padding: 8px 0; text-align: right; font-weight: bold;">
                        {modified_lines_html}
                    </td>
                </tr>
            </table>
        </div>
        
        <!-- Change summary -->
        <div style="background-color: white; padding: 20px; border-radius: 8px; margin-bottom: 20px;">
            <h3 style="margin: 0 0 10px 0; color: #495057; font-size: 16px;">📝 Change summary</h3>
            <div style="background-color: #f8f9fa; padding: 15px; border-radius: 5px; font-family: 'Courier New', monospace; font-size: 13px; white-space: pre-wrap; overflow-x: auto;">
{diff_summary_html}
            </div>
        </div>
        
        <!-- Timestamp -->
        <div style="text-align: center; color: #6c757d; font-size: 13px; margin-top: 20px;">
            <p style="margin: 0;">📅 Detected on: {timestamp_html}</p>
        </div>
        
    </div>
    
    <!-- Footer -->
    <div style="text-align: center; margin-top: 20px; padding: 20px; color: #6c757d; font-size: 12px;">
        <p style="margin: 0 0 10px 0;">
            This alert was generated automatically by <strong>Monitor Agent</strong>
        </p>
        <p style="margin: 0;">
            🤖 Powered by Groq AI + Firecrawl
        </p>
    </div>
    
</body>
</html>
        """
        
        return html

    def _create_text_fallback(self, notification: ChangeNotification) -> str:
        """
        Crée une version texte simple de l'email (fallback)
        
        Args:
            notification: Données de notification
            
        Returns:
            Texte formaté
        """
        text = f"""
🔍 MONITOR AGENT - CHANGE DETECTED

📋 Instruction: {notification.instruction}

🌐 Monitored site: {notification.url}

👁️ Monitored elements: {', '.join(notification.elements_watched)}

📊 STATISTICS
===============
{notification.metric_label}: {self._metric_text(notification)}
{self._threshold_text(notification)}

✚ Lines added: {notification.added_lines}
✖ Lines removed: {notification.removed_lines}
✎ Lines modified: {notification.modified_lines}

📝 CHANGE SUMMARY
=========================
{notification.diff_summary}

📅 Detected on: {notification.timestamp}

---
This alert was generated automatically by Monitor Agent
🤖 Powered by Groq AI + Firecrawl
        """
        
        return text.strip()

    @staticmethod
    def _metric_text(notification: ChangeNotification) -> str:
        if notification.metric_type == "entity_percent" and notification.metric_value is not None:
            return f"{notification.metric_value:.2f}%"
        if notification.metric_type == "meaningful_change":
            return "Detected"
        return f"{notification.change_score:.2f}%"

    @staticmethod
    def _threshold_text(notification: ChangeNotification) -> str:
        if notification.metric_type == "meaningful_change":
            return "Alert rule: any meaningful change"
        return f"Alert threshold: {notification.threshold}%"

    def send_notification(self, notification: ChangeNotification, 
                         smtp_server: str = "smtp.gmail.com",
                         smtp_port: int = 587,
                         app_password: Optional[str] = None) -> bool:
        """
        Envoie une notification par email
        
        Args:
            notification: Données de notification
            smtp_server: Serveur SMTP (défaut: Gmail)
            smtp_port: Port SMTP (défaut: 587)
            app_password: Mot de passe d'application Gmail (optionnel, utilise .env par défaut)
            
        Returns:
            True si envoyé avec succès
            
        Note:
            Pour Gmail, vous devez créer un "App Password":
            https://myaccount.google.com/apppasswords
        """
        # Utiliser l'App Password depuis .env si non fourni
        if app_password is None:
            app_password = GMAIL_APP_PASSWORD

        self.last_outcome_unknown = False
        try:
            if not self.sender_email or not self.recipient_email:
                logger.error(
                    "Email notification is not configured; set GMAIL_SENDER_EMAIL "
                    "and GMAIL_RECIPIENT_EMAIL"
                )
                return False

            logger.info("📧 Preparing notification email")
            
            # Créer le message
            msg = MIMEMultipart('alternative')
            msg['Subject'] = f"🔍 Change detected: {notification.instruction}"
            msg['From'] = self.sender_email
            msg['To'] = self.recipient_email
            msg['Date'] = datetime.now().strftime("%a, %d %b %Y %H:%M:%S %z")
            
            # Version texte (fallback)
            text_part = MIMEText(self._create_text_fallback(notification), 'plain', 'utf-8')
            msg.attach(text_part)
            
            # Version HTML
            html_part = MIMEText(self._create_html_template(notification), 'html', 'utf-8')
            msg.attach(html_part)
            
            # Connexion au serveur SMTP
            if app_password:
                logger.info(f"📤 Connecting to SMTP server: {smtp_server}:{smtp_port}")
                
                with smtplib.SMTP(smtp_server, smtp_port) as server:
                    server.starttls()  # Activer TLS
                    server.login(self.sender_email, app_password)
                    self.last_outcome_unknown = True
                    server.send_message(msg)
                    self.last_outcome_unknown = False
                
                logger.info("✅ Email sent successfully!")
                return True
            else:
                logger.error("No Gmail app password configured; email was not sent")
                return False

        except smtplib.SMTPAuthenticationError:
            self.last_outcome_unknown = False
            logger.error("❌ SMTP authentication error")
            logger.error("   Check your email and app password")
            logger.error("   Create an App Password: https://myaccount.google.com/apppasswords")
            return False
            
        except smtplib.SMTPException as e:
            logger.error(f"❌ SMTP error: {e}")
            return False
            
        except Exception as e:
            logger.error(f"❌ Error sending email: {e}")
            return False

    def send_change_alert(self, 
                         url: str,
                         instruction: str,
                         change_score: float,
                         threshold: float,
                         added: int,
                         removed: int,
                         modified: int,
                         diff_summary: str,
                         elements_watched: List[str],
                         app_password: Optional[str] = None) -> bool:
        """
        Raccourci pour envoyer une alerte de changement
        
        Args:
            url: URL surveillée
            instruction: Instruction originale
            change_score: Change score (%)
            threshold: Alert threshold (%)
            added: Lines added
            removed: Lines removed
            modified: Lines modified
            diff_summary: Change summary
            elements_watched: Monitored elements
            app_password: Mot de passe d'application Gmail
            
        Returns:
            True si envoyé
        """
        notification = ChangeNotification(
            url=url,
            instruction=instruction,
            change_score=change_score,
            threshold=threshold,
            added_lines=added,
            removed_lines=removed,
            modified_lines=modified,
            diff_summary=diff_summary,
            timestamp=datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
            elements_watched=elements_watched
        )
        
        return self.send_notification(notification, app_password=app_password)


# ========================================
# CONVENIENCE FUNCTIONS
# ========================================

def send_change_notification(url: str, instruction: str, change_score: float,
                            threshold: float, added: int, removed: int, modified: int,
                            diff_summary: str, elements_watched: List[str],
                            app_password: Optional[str] = None,
                            sender_email: Optional[str] = None,
                            recipient_email: Optional[str] = None) -> bool:
    """
    Envoie rapidement une notification de changement
    
    Returns:
        True si envoyé avec succès
    """
    notifier = GmailNotifier(sender_email, recipient_email)
    return notifier.send_change_alert(
        url=url,
        instruction=instruction,
        change_score=change_score,
        threshold=threshold,
        added=added,
        removed=removed,
        modified=modified,
        diff_summary=diff_summary,
        elements_watched=elements_watched,
        app_password=app_password
    )


# ========================================
# EXPORT
# ========================================

__all__ = [
    'GmailNotifier',
    'ChangeNotification',
    'send_change_notification'
]
