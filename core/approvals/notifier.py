"""
Pending-approval notifications: one email digest + one Slack message per batch.
Each channel fails independently (log-and-continue). Never raises.
"""

import logging
from datetime import datetime

from config import settings
from core.actions.base import ActionResult, ProposedAction
from core.actions.executions import ActionExecutionService
from core.actions.handlers.slack import SlackActionHandler
from src.modules.gmail_notifier import GmailNotifier, ChangeNotification

logger = logging.getLogger(__name__)


class ApprovalNotifier:
    def __init__(self, db=None):
        self.db = db
        self.slack_handler = SlackActionHandler()

    def notify_pending(
        self, site, requests, *, run_id=None, change_id=None, approval_ids=None
    ) -> None:
        if not requests:
            return
        self._notify_email(site, requests, run_id, change_id)
        self._notify_slack(site, requests, run_id, change_id, approval_ids)

    def _notify_email(self, site, requests, run_id=None, change_id=None) -> None:
        try:
            if not settings.GMAIL_RECIPIENT_EMAIL:
                return
            summary = "\n".join(
                f"- {r.get('action_type') or r.get('type')} (risk {r['risk_score']:.2f})" for r in requests
            )
            notification = ChangeNotification(
                url=getattr(site, "url", None) or "",
                instruction="Actions awaiting your approval",
                change_score=0.0,
                threshold=1.0,
                added_lines=0,
                removed_lines=0,
                modified_lines=0,
                diff_summary=f"{len(requests)} action(s) need approval on site {site.id}:\n{summary}",
                timestamp=datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                elements_watched=[],
            )
            def send_email():
                notifier = GmailNotifier()
                ok = notifier.send_notification(notification)
                return ActionResult(
                    success=ok,
                    type="approval_notification_email",
                    message="Approval email sent" if ok else "Approval email failed",
                    outcome_unknown=(
                        not ok
                        and getattr(notifier, "last_outcome_unknown", False) is True
                    ),
                )

            result = self._execute_notification(
                "approval_notification_email",
                send_email,
                site,
                run_id,
                change_id,
            )
            if not result.success:
                logger.warning("approval email notification failed")
        except Exception:
            logger.exception("approval email notification failed")

    def _notify_slack(
        self, site, requests, run_id=None, change_id=None, approval_ids=None
    ) -> None:
        try:
            webhook = getattr(site, "slack_webhook", None) or ""
            if not webhook:
                return
            text = "\n".join(
                f"- {r.get('action_type') or r.get('type')} (risk {r['risk_score']:.2f})" for r in requests
            )
            proposed = ProposedAction(
                type="slack",
                risk_score=0.0,
                payload={
                    "webhook": webhook,
                    "text": f"{len(requests)} action(s) need approval on site {site.id}:\n{text}",
                    "url": getattr(site, "url", None) or "",
                    "change_score": 0.0,
                    "severity": "info",
                    "site_id": site.id,
                },
                description="Pending approvals notification",
            )
            result = self._execute_notification(
                "approval_notification_slack",
                lambda: self.slack_handler.execute(proposed),
                site,
                run_id,
                change_id,
                retry_context=(
                    {
                        "source": "approval_notification",
                        "run_id": run_id,
                        "site_id": site.id,
                        "action_type": "approval_notification_slack",
                        "approval_ids": sorted(set(approval_ids)),
                    }
                    if approval_ids
                    and all(isinstance(item, int) for item in approval_ids)
                    else None
                ),
                retry_policy="safe_failure_only",
                retry_proposal=proposed,
                retry_handler=self.slack_handler,
            )
            if not result.success:
                logger.warning("slack approval notification failed: %s", result.message)
        except Exception:
            logger.exception("slack approval notification failed")

    def _execute_notification(
        self,
        action_type,
        callback,
        site,
        run_id,
        change_id,
        *,
        retry_context=None,
        retry_policy="never",
        retry_proposal=None,
        retry_handler=None,
    ) -> ActionResult:
        if self.db is None or not run_id:
            return callback()
        return ActionExecutionService.execute_callback(
            self.db,
            action_type=action_type,
            callback=callback,
            run_id=run_id,
            site_id=getattr(site, "id", None),
            change_id=change_id,
            retry_context=retry_context,
            retry_policy=retry_policy if retry_context else "never",
            retry_disabled_reason=(
                None
                if retry_context
                else "approval_ids_unavailable"
                if action_type == "approval_notification_slack"
                else "smtp_non_idempotent"
            ),
            retry_proposal=retry_proposal if retry_context else None,
            retry_handler=retry_handler if retry_context else None,
        )
