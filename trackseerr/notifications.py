"""Outbound notification engine for TrackSeerr.

Supports Discord, Telegram, Pushover, generic Webhooks, and Email (SMTP),
dispatched asynchronously via background threads to prevent blocking API responses.
"""

from datetime import datetime, timezone
from email.message import EmailMessage
import html
import json
import logging
import os
import smtplib
import sqlite3
import ssl
import threading
from typing import Any, Optional, Union

import httpx

from trackseerr.models import NotificationChannelType, NotificationEvent
from trackseerr.read_only import is_read_only, log_blocked
from trackseerr.security import is_safe_service_url
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

USER_FACING_EVENTS: frozenset[str] = frozenset({
    NotificationEvent.REQUEST_APPROVED.value,
    NotificationEvent.REQUEST_REJECTED.value,
    NotificationEvent.DOWNLOAD_STARTED.value,
    NotificationEvent.ITEM_AVAILABLE.value,
    NotificationEvent.DOWNLOAD_FAILED.value,
    NotificationEvent.ISSUE_UPDATED.value,
    NotificationEvent.ISSUE_RESOLVED.value,
})

ADMIN_DEFAULT_OFF: frozenset[str] = frozenset({
    NotificationEvent.DOWNLOAD_STARTED.value,
    NotificationEvent.ITEM_AVAILABLE.value,
    NotificationEvent.IMPORT_COMPLETED.value,
    NotificationEvent.REQUEST_APPROVED.value,
    NotificationEvent.REQUEST_REJECTED.value,
    NotificationEvent.ISSUE_UPDATED.value,
    NotificationEvent.ISSUE_RESOLVED.value,
})

ADMIN_EVENT_LINKS: dict[str, str] = {
    NotificationEvent.HEALTH_ISSUE.value: "#/settings/system/status",
    NotificationEvent.HEALTH_RECOVERED.value: "#/settings/system/status",
    NotificationEvent.DOWNLOAD_STALLED.value: "#/activity/queue",
    NotificationEvent.IMPORT_NEEDS_ATTENTION.value: "#/activity/queue",
    NotificationEvent.IMPORT_COMPLETED.value: "#/activity/history",
    NotificationEvent.DOWNLOAD_FAILED.value: "#/activity/queue",
    NotificationEvent.DOWNLOAD_STARTED.value: "#/activity/queue",
    NotificationEvent.TASK_FAILED.value: "#/settings/system/tasks",
    NotificationEvent.UPDATE_AVAILABLE.value: "#/settings/system/status",
    NotificationEvent.USER_JOINED.value: "#/settings/requests/users",
    NotificationEvent.REQUEST_CREATED.value: "#/requests/pending",
    NotificationEvent.REQUEST_QUOTA_REACHED.value: "#/requests/pending",
    NotificationEvent.SLSKD_CHALLENGE.value: "#/activity/review",
}


def imported_album_folder(paths: list[str]) -> Optional[str]:
    """Return the common parent folder for imported file paths, or None if empty."""
    if not paths:
        return None
    parents = [os.path.dirname(p) for p in paths]
    try:
        return os.path.commonpath(parents)
    except ValueError:
        return parents[0]


def build_import_completed_payload(
    *,
    source: str,
    artist: Optional[str],
    album: Optional[str],
    imported_paths: list[str],
    replaced_paths: Optional[list[str]] = None,
    download_id: Optional[str] = None,
    request_id: Optional[str] = None,
    artist_mbid: Optional[str] = None,
    release_group_mbid: Optional[str] = None,
) -> dict[str, Any]:
    """Build structured payload for an import_completed notification event."""
    paths_list = list(imported_paths)
    replaced_list = list(replaced_paths or [])
    return {
        "schema_version": 1,
        "source": source,
        "artist": artist,
        "album": album,
        "album_folder": imported_album_folder(paths_list),
        "imported_paths": paths_list,
        "file_count": len(paths_list),
        "is_upgrade": bool(replaced_list),
        "replaced_paths": replaced_list,
        "download_id": download_id,
        "request_id": request_id,
        "artist_mbid": artist_mbid,
        "release_group_mbid": release_group_mbid,
    }


def admin_pref_default(event: str) -> tuple[bool, bool]:
    """Default (in_app, push) preferences for admins when no preference row exists."""
    if event in ADMIN_DEFAULT_OFF:
        return False, False
    return True, False


def get_admin_event_link(event: str, data: dict[str, Any]) -> str:
    """Resolves target URL for an admin event notification."""
    if data.get("link"):
        return str(data["link"])
    if event.startswith("issue_"):
        issue_id = data.get("issue_id") or data.get("id")
        return f"#/requests/issues/{issue_id}" if issue_id else "#/requests/issues"
    return ADMIN_EVENT_LINKS.get(event, "#/activity/history")


def _format_health_notification(
    event: str, data: dict[str, Any], artist: str, title: str
) -> Optional[tuple[str, str]]:
    """Formats system health and download alert notifications."""
    if event == NotificationEvent.HEALTH_ISSUE.value:
        label = str(data.get("label") or "System")
        message = str(data.get("message") or "Problem detected")
        since = str(data.get("since") or "recently")
        return f"{label}: problem", f"{message} (failing since {since})."
    if event == NotificationEvent.HEALTH_RECOVERED.value:
        label = str(data.get("label") or "System")
        return f"{label}: back to normal", f"{label} is working again."
    if event == NotificationEvent.DOWNLOAD_STALLED.value:
        minutes = data.get("minutes") or 0
        client = str(data.get("client") or "client")
        return f"Download stalled: {artist} - {title}", f"No progress for {minutes} minutes on {client}."
    if event == NotificationEvent.IMPORT_NEEDS_ATTENTION.value:
        reason = str(data.get("reason") or "Import requires manual attention.")
        return f"Import needs attention: {artist} - {title}", f"{reason} Open the queue to import it by hand."
    return None


def _format_import_completed_notification(data: dict[str, Any]) -> tuple[str, str]:
    """Formats an import_completed admin notification."""
    artist = str(data.get("artist") or "Unknown Artist")
    album_name = str(data.get("album") or "Unknown Album")
    file_count = data.get("file_count")
    if file_count is None:
        file_count = len(data.get("imported_paths") or [])
    album_folder = str(data.get("album_folder") or "library")
    subj = f"Imported: {artist} - {album_name}"
    body = f"{file_count} file(s) imported into {album_folder}"
    if data.get("is_upgrade"):
        body += " (upgrade)"
    return subj, body


def _format_admin_notification(event: str, data: dict[str, Any]) -> Optional[tuple[str, str]]:
    """Formats admin task, update, user, quota, import, and challenge notifications."""
    if event == NotificationEvent.IMPORT_COMPLETED.value:
        return _format_import_completed_notification(data)
    if event == NotificationEvent.TASK_FAILED.value:
        label = data.get("label") or data.get("task_id") or "Task"
        message = str(data.get("message") or "")
        return f"Task failed: {label}", message
    if event == NotificationEvent.UPDATE_AVAILABLE.value:
        version = data.get("version")
        current = data.get("current")
        release_url = data.get("release_url")
        return f"TrackSeerr {version} is available", f"You are on {current}. Release notes: {release_url}"
    if event == NotificationEvent.USER_JOINED.value:
        username = data.get("username") or "A user"
        return f"New user: {username}", f"{username} signed in for the first time."
    if event == NotificationEvent.REQUEST_QUOTA_REACHED.value:
        username = data.get("username") or "A user"
        message = str(data.get("message") or "")
        return f"{username} hit their request limit", message
    if event == NotificationEvent.SLSKD_CHALLENGE.value:
        username = data.get("username") or "A user"
        download_title = data.get("download_title") or "a download"
        return (
            "A Soulseek sharer asked for a reply",
            f'{username} wants a chat reply before sharing "{download_title}". Answer it in Activity → Needs review.',
        )
    return None


def _format_issue_notification(
    event: str, data: dict[str, Any], artist: str, title: str, username: Optional[str]
) -> Optional[tuple[str, str]]:
    """Formats issue reported, updated, and resolved notifications."""
    if event == NotificationEvent.ISSUE_REPORTED.value:
        issue_type = data.get("issue_type") or "Issue"
        details = data.get("problem_details") or ""
        return (
            f"Issue Reported: {artist} - {title} ({issue_type})",
            f"{username or 'A user'} reported an issue ({issue_type}) for '{artist} - {title}': {details}",
        )
    if event == NotificationEvent.ISSUE_UPDATED.value:
        issue_type = data.get("issue_type") or "Issue"
        update = data.get("update") or "Issue updated"
        return (
            f"Issue Updated: {artist} - {title} ({issue_type})",
            f"{update} on the {issue_type} issue for '{artist} - {title}' (status: {data.get('status') or 'unknown'}).",
        )
    if event == NotificationEvent.ISSUE_RESOLVED.value:
        issue_type = data.get("issue_type") or "Issue"
        outcome = "closed as won't fix" if data.get("status") == "wont_fix" else "resolved"
        return (
            f"Issue {outcome.capitalize()}: {artist} - {title} ({issue_type})",
            f"The {issue_type} issue for '{artist} - {title}' was {outcome}.",
        )
    return None


def format_notification(event: str, data: dict[str, Any]) -> tuple[str, str]:
    """Generates user-friendly title and message for a given notification event."""
    artist = str(data.get("artist") or "Unknown Artist")
    title = str(data.get("title") or "Unknown Title")
    item_type = str(data.get("item_type") or "music")
    username = data.get("username")
    album = data.get("album")

    health_res = _format_health_notification(event, data, artist, title)
    if health_res is not None:
        return health_res

    admin_res = _format_admin_notification(event, data)
    if admin_res is not None:
        return admin_res

    issue_res = _format_issue_notification(event, data, artist, title, username)
    if issue_res is not None:
        return issue_res

    if event == NotificationEvent.REQUEST_CREATED.value:
        subj = f"Music Requested: {artist} - {title}"
        body = f"{username or 'A user'} requested {item_type} '{artist} - {title}'"
        if album:
            body += f" (Album: {album})"
    elif event == NotificationEvent.REQUEST_APPROVED.value:
        subj = f"Request Approved: {artist} - {title}"
        body = f"Request for {item_type} '{artist} - {title}' was approved."
    elif event == NotificationEvent.REQUEST_REJECTED.value:
        subj = f"Request Rejected: {artist} - {title}"
        body = f"Request for {item_type} '{artist} - {title}' was rejected."
    elif event == NotificationEvent.DOWNLOAD_STARTED.value:
        client = data.get("client")
        release = data.get("release") or title
        subj = f"Download Started: {artist} - {title}"
        body = f"Grabbed release '{release}'"
        if client:
            body += f" via download client '{client}'."
        else:
            body += "."
    elif event == NotificationEvent.ITEM_AVAILABLE.value:
        subj = f"Music Available: {artist} - {title} is ready in your library!"
        body = f"'{artist} - {title}' has been imported and is now ready in your library."
    elif event == NotificationEvent.DOWNLOAD_FAILED.value:
        err = data.get("error_message") or data.get("error") or "Unknown error"
        subj = f"Download Failed: {artist} - {title}"
        body = f"Failed to download/import '{artist} - {title}': {err}."
    elif event == NotificationEvent.QUALITY_UNAVAILABLE.value:
        searches = data.get("searches")
        qualities = data.get("qualities")
        profile = data.get("profile")
        subj = f"Only lower quality found: {artist} - {title}"
        body = (
            f"Searched {searches} times. Only {qualities} found, which the '{profile}' profile does not allow. "
            f"Keep waiting, or allow these formats in the profile."
        )
    elif event == NotificationEvent.SOURCE_UNAVAILABLE.value:
        source = str(data.get("source") or "Soulseek")
        reason = str(data.get("reason") or "unknown")
        subj = f"{source} is not connected"
        body = f"Searches are paused until it connects again. Check slskd. Reason: {reason}"
    else:
        subj = f"TrackSeerr Notification: {event}"
        body = f"Notification event '{event}' for '{artist} - {title}'."

    return subj, body


def _owner_user_id(database: Optional[Database], data: dict[str, Any]) -> Optional[str]:
    """Resolves owning user ID for notification dispatch."""
    owner_user_id = data.get("user_id") or data.get("requested_by") or data.get("reporter_id")
    if not owner_user_id and database is not None:
        if data.get("request_id"):
            try:
                req_row = database.get_request(data["request_id"])
                if req_row:
                    owner_user_id = req_row.get("user_id")
            except Exception as e:
                logger.debug("Could not lookup request owner for notification dispatch: %s", e)
        elif data.get("issue_id"):
            try:
                issue_row = database.get_issue(data["issue_id"])
                if issue_row:
                    owner_user_id = issue_row.get("user_id")
            except Exception as e:
                logger.debug("Could not lookup issue owner for notification dispatch: %s", e)
    return str(owner_user_id) if owner_user_id is not None else None


class NotificationDispatcher:
    """Manages notification channels, background dispatching, and live test delivery."""

    def format_notification(self, event: str, data: dict[str, Any]) -> tuple[str, str]:
        """Exposes title/message formatting on the dispatcher instance."""
        return format_notification(event, data)

    def _send_discord(
        self,
        webhook_url: str,
        title: str,
        message: str,
        data: dict[str, Any],
        event: Optional[str] = None,
        allow_lan: bool = True,
    ) -> None:
        """Dispatches an embedded notification payload to a Discord webhook."""
        if not is_safe_service_url(webhook_url, allow_lan=allow_lan):
            raise ValueError(f"Prohibited Discord webhook URL (SSRF protection): '{webhook_url}'")

        # Color: green for available/imported, blue for requested/approved/download_started, red for failed/rejected/issue
        if event in (
            NotificationEvent.ITEM_AVAILABLE.value,
            NotificationEvent.IMPORT_COMPLETED.value,
            "available",
        ):
            color = 0x2ECC71  # Green
        elif event in (
            NotificationEvent.DOWNLOAD_FAILED.value,
            NotificationEvent.REQUEST_REJECTED.value,
            "failed",
        ):
            color = 0xE74C3C  # Red
        elif event in (
            NotificationEvent.ISSUE_REPORTED.value,
            NotificationEvent.ISSUE_UPDATED.value,
            "issue_reported",
        ):
            color = 0xE67E22  # Orange
        elif event == NotificationEvent.ISSUE_RESOLVED.value:
            color = 0x2ECC71  # Green
        else:
            color = 0x3498DB  # Blue

        embed: dict[str, Any] = {
            "title": title[:256],
            "description": message[:2048],
            "color": color,
            "fields": [],
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        if data.get("artist"):
            embed["fields"].append({"name": "Artist", "value": str(data["artist"]), "inline": True})
        if data.get("title"):
            embed["fields"].append({"name": "Title", "value": str(data["title"]), "inline": True})
        if data.get("album"):
            embed["fields"].append({"name": "Album", "value": str(data["album"]), "inline": True})
        if data.get("issue_type"):
            embed["fields"].append({"name": "Issue Type", "value": str(data["issue_type"]), "inline": True})
        if data.get("username"):
            embed["fields"].append({"name": "Reported By" if event in (NotificationEvent.ISSUE_REPORTED.value, NotificationEvent.ISSUE_UPDATED.value, NotificationEvent.ISSUE_RESOLVED.value) else "Requested By", "value": str(data["username"]), "inline": True})
        if data.get("problem_details"):
            embed["fields"].append({"name": "Details", "value": str(data["problem_details"])[:1024], "inline": False})
        if data.get("client"):
            embed["fields"].append({"name": "Client", "value": str(data["client"]), "inline": True})
        if data.get("application_url"):
            embed["url"] = str(data["application_url"])
            embed["fields"].append({"name": "TrackSeerr", "value": f"[Open TrackSeerr]({data['application_url']})", "inline": True})
        if data.get("cover_url"):
            embed["thumbnail"] = {"url": str(data["cover_url"])}

        payload = {
            "username": "TrackSeerr",
            "embeds": [embed],
        }

        with httpx.Client(timeout=10.0) as client:
            resp = client.post(webhook_url, json=payload)
            resp.raise_for_status()

    def _send_telegram(
        self,
        bot_token: str,
        chat_id: str,
        title: str,
        message: str,
        data: dict[str, Any],
    ) -> None:
        """Dispatches an HTML-formatted message to the Telegram Bot API."""
        if not bot_token or not chat_id:
            raise ValueError("Telegram configuration must contain 'bot_token' and 'chat_id'")

        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        escaped_title = html.escape(title)
        escaped_message = html.escape(message)
        text = f"<b>{escaped_title}</b>\n{escaped_message}"
        if data.get("application_url"):
            app_url = html.escape(str(data["application_url"]))
            text += f'\n\n<a href="{app_url}">Open in TrackSeerr</a>'

        payload = {
            "chat_id": str(chat_id),
            "text": text,
            "parse_mode": "HTML",
        }

        with httpx.Client(timeout=10.0) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()

    def _send_pushover(
        self,
        user_key: str,
        app_token: str,
        title: str,
        message: str,
        data: dict[str, Any],
    ) -> None:
        """Dispatches a push notification via the Pushover REST API."""
        if not user_key or not app_token:
            raise ValueError("Pushover configuration must contain 'user_key' and 'app_token'")

        url = "https://api.pushover.net/1/messages.json"
        payload = {
            "token": str(app_token),
            "user": str(user_key),
            "title": title[:250],
            "message": message[:1024],
        }
        if data.get("application_url"):
            payload["url"] = str(data["application_url"])
            payload["url_title"] = "Open in TrackSeerr"

        with httpx.Client(timeout=10.0) as client:
            resp = client.post(url, data=payload)
            resp.raise_for_status()

    def _send_webhook(
        self,
        webhook_url: str,
        event: str,
        data: dict[str, Any],
        secret_header: Optional[str] = None,
        allow_lan: bool = True,
    ) -> None:
        """Dispatches an HTTP POST webhook containing the complete event payload."""
        if not is_safe_service_url(webhook_url, allow_lan=allow_lan):
            raise ValueError(f"Prohibited webhook URL (SSRF protection): '{webhook_url}'")

        headers = {"Content-Type": "application/json"}
        if secret_header:
            headers["X-TrackSeerr-Secret"] = str(secret_header)

        payload = {
            "event": event,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": data,
        }
        if data.get("application_url"):
            payload["application_url"] = str(data["application_url"])

        with httpx.Client(timeout=10.0) as client:
            resp = client.post(webhook_url, json=payload, headers=headers)
            resp.raise_for_status()

    def _send_email(
        self,
        smtp_host: str,
        smtp_port: int,
        username: Optional[str],
        password: Optional[str],
        use_tls: bool,
        use_ssl: bool,
        from_addr: str,
        to_addr: str,
        title: str,
        message: str,
        data: Optional[dict[str, Any]] = None,
    ) -> None:
        """Dispatches an email notification via standard library SMTP."""
        if not smtp_host:
            raise ValueError("Missing 'smtp_host' in Email configuration")
        if not from_addr:
            raise ValueError("Missing 'from_addr' in Email configuration")
        if not to_addr:
            raise ValueError("Missing 'to_addr' in Email configuration")

        body = message
        if data and data.get("application_url"):
            body += f"\n\nOpen in TrackSeerr: {data['application_url']}"

        msg = EmailMessage()
        msg["Subject"] = f"[TrackSeerr] {title}"
        msg["From"] = from_addr
        msg["To"] = to_addr
        msg.set_content(body)

        port = int(smtp_port) if smtp_port else (465 if use_ssl else 587)

        if use_ssl or port == 465:
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(smtp_host, port, context=context, timeout=10.0) as server:
                if username and password:
                    server.login(username, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, port, timeout=10.0) as server:
                if use_tls:
                    context = ssl.create_default_context()
                    server.starttls(context=context)
                if username and password:
                    server.login(username, password)
                server.send_message(msg)

    def _send_to_channel(
        self,
        channel: dict[str, Any],
        event: str,
        data: dict[str, Any],
        allow_lan: Optional[bool] = None,
    ) -> None:
        """Routes notification payload to the matching driver for a configured channel."""
        channel_type = str(channel.get("channel_type", "")).lower().strip()
        config = channel.get("config") or {}
        title, message = self.format_notification(event, data)
        effective_allow_lan = (
            allow_lan if allow_lan is not None else (channel.get("owner_user_id") is None)
        )

        if channel_type == NotificationChannelType.DISCORD.value:
            webhook_url = config.get("webhook_url")
            if not webhook_url:
                raise ValueError("Missing 'webhook_url' in Discord configuration")
            self._send_discord(
                webhook_url=webhook_url,
                title=title,
                message=message,
                data=data,
                event=event,
                allow_lan=effective_allow_lan,
            )
        elif channel_type == NotificationChannelType.TELEGRAM.value:
            bot_token = config.get("bot_token")
            chat_id = config.get("chat_id")
            if not bot_token or not chat_id:
                raise ValueError("Missing 'bot_token' or 'chat_id' in Telegram configuration")
            self._send_telegram(
                bot_token=bot_token,
                chat_id=chat_id,
                title=title,
                message=message,
                data=data,
            )
        elif channel_type == NotificationChannelType.PUSHOVER.value:
            user_key = config.get("user_key")
            app_token = config.get("app_token") or config.get("token")
            if not user_key or not app_token:
                raise ValueError("Missing 'user_key' or 'app_token' in Pushover configuration")
            self._send_pushover(
                user_key=user_key,
                app_token=app_token,
                title=title,
                message=message,
                data=data,
            )
        elif channel_type == NotificationChannelType.WEBHOOK.value:
            webhook_url = config.get("webhook_url")
            secret_header = config.get("secret_header") or config.get("secret")
            if not webhook_url:
                raise ValueError("Missing 'webhook_url' in Webhook configuration")
            self._send_webhook(
                webhook_url=webhook_url,
                event=event,
                data=data,
                secret_header=secret_header,
                allow_lan=effective_allow_lan,
            )
        elif channel_type == NotificationChannelType.EMAIL.value:
            if channel.get("owner_user_id") is not None:
                raise ValueError("Email channels are not supported for user channels")
            smtp_host = config.get("smtp_host")
            smtp_port = int(config.get("smtp_port") or 587)
            username = config.get("username")
            password = config.get("password")
            use_tls = bool(config.get("use_tls", True))
            use_ssl = bool(config.get("use_ssl", False))
            from_addr = config.get("from_addr") or config.get("from_email")
            to_addr = config.get("to_addr") or config.get("to_email")
            self._send_email(
                smtp_host=smtp_host or "",
                smtp_port=smtp_port,
                username=username,
                password=password,
                use_tls=use_tls,
                use_ssl=use_ssl,
                from_addr=from_addr or "",
                to_addr=to_addr or "",
                title=title,
                message=message,
                data=data,
            )
        else:
            raise ValueError(f"Unsupported notification channel type '{channel_type}'")

    def _send_web_push(
        self,
        db: Database,
        user_id: str,
        event: str,
        data: dict[str, Any],
    ) -> None:
        """Sends Web Push notification to all active subscriptions for the given user."""
        try:
            subs = db.get_user_web_push_subscriptions(user_id)
        except Exception as e:
            logger.warning("Failed to fetch Web Push subscriptions for user '%s': %s", user_id, e)
            return

        if not subs:
            return

        title, message = self.format_notification(event, data)
        link = data.get("link")
        if not link:
            if "issue" in event or data.get("issue_id"):
                iid = data.get("issue_id") or data.get("id")
                link = f"#/requests/issues/{iid}" if iid else "#/requests"
            else:
                link = "#/requests"

        payload = json.dumps({
            "title": title,
            "body": message,
            "url": link,
            "tag": f"ts-{event}",
        })

        try:
            pub_key, priv_key, vapid_sub = db.get_or_create_vapid_keys()
        except Exception as e:
            logger.warning("Failed to obtain VAPID keys for Web Push: %s", e)
            return

        import pywebpush
        from pywebpush import WebPushException

        vapid_claims = {"sub": vapid_sub}

        for sub in subs:
            sub_id = sub["id"]
            endpoint = sub["endpoint"]
            sub_info = {
                "endpoint": endpoint,
                "keys": {
                    "p256dh": sub["p256dh"],
                    "auth": sub["auth"],
                },
            }
            try:
                pywebpush.webpush(
                    subscription_info=sub_info,
                    data=payload,
                    vapid_private_key=priv_key,
                    vapid_claims=vapid_claims,
                )
                db.record_web_push_success(sub_id)
                logger.info("Successfully delivered Web Push to user '%s' (subscription %s)", user_id, sub_id)
            except WebPushException as e:
                status_code = getattr(e, "status_code", None)
                if status_code in (404, 410):
                    logger.info("Web Push subscription %s returned %s, deleting subscription", sub_id, status_code)
                    db.delete_web_push_subscription_by_id(sub_id)
                else:
                    failures = db.increment_web_push_failure(sub_id)
                    logger.warning("Web Push delivery failed for %s (%s consecutive failures): %s", sub_id, failures, e)
                    if failures >= 5:
                        logger.info("Deleting Web Push subscription %s after 5 consecutive failures", sub_id)
                        db.delete_web_push_subscription_by_id(sub_id)
            except Exception as e:
                failures = db.increment_web_push_failure(sub_id)
                logger.warning("Unexpected error during Web Push for %s (%s consecutive failures): %s", sub_id, failures, e)
                if failures >= 5:
                    logger.info("Deleting Web Push subscription %s after 5 consecutive failures", sub_id)
                    db.delete_web_push_subscription_by_id(sub_id)

    def send_push_test(
        self,
        db: Database,
        user_id: str,
    ) -> tuple[bool, str]:
        """Synchronously sends a test Web Push notification to user_id."""
        if is_read_only():
            log_blocked("push test")
            return False, "READ_ONLY=1: outbound action blocked"

        subs = db.get_user_web_push_subscriptions(user_id)
        if not subs:
            return False, "No push subscriptions found for this device or account"

        payload = json.dumps({
            "title": "TrackSeerr Test Notification",
            "body": "Web Push notifications are working!",
            "url": "#/settings/account",
            "tag": "test-push",
        })

        try:
            pub_key, priv_key, vapid_sub = db.get_or_create_vapid_keys()
        except Exception as e:
            logger.warning("Failed to obtain VAPID keys for test Web Push: %s", e)
            return False, f"VAPID key error: {e}"

        import pywebpush
        from pywebpush import WebPushException

        vapid_claims = {"sub": vapid_sub}
        delivered = 0
        last_error = ""

        for sub in subs:
            sub_id = sub["id"]
            endpoint = sub["endpoint"]
            sub_info = {
                "endpoint": endpoint,
                "keys": {
                    "p256dh": sub["p256dh"],
                    "auth": sub["auth"],
                },
            }
            try:
                pywebpush.webpush(
                    subscription_info=sub_info,
                    data=payload,
                    vapid_private_key=priv_key,
                    vapid_claims=vapid_claims,
                )
                db.record_web_push_success(sub_id)
                delivered += 1
            except WebPushException as e:
                status_code = getattr(e, "status_code", None)
                if status_code in (404, 410):
                    db.delete_web_push_subscription_by_id(sub_id)
                else:
                    db.increment_web_push_failure(sub_id)
                last_error = str(e)
            except Exception as e:
                db.increment_web_push_failure(sub_id)
                last_error = str(e)

        if delivered > 0:
            return True, f"Test notification sent to {delivered} active subscription(s)"
        return False, last_error or "Failed to deliver push notification"

    def _deliver_admin_tray(
        self,
        database: Database,
        event: str,
        data: dict[str, Any],
        skip_user_ids: set[str],
    ) -> None:
        """Delivers notification to admin trays and web push."""
        try:
            users = database.list_users()
        except sqlite3.Error as e:
            logger.warning("Failed to list users for admin tray delivery on '%s': %s", event, e)
            return

        title, message = self.format_notification(event, data)
        link = get_admin_event_link(event, data)
        default_pref = admin_pref_default(event)

        for u in users:
            uid = str(u.get("id"))
            if not u.get("is_admin") or u.get("disabled") or uid in skip_user_ids:
                continue
            try:
                in_app, push = database.get_user_notification_pref(
                    uid, event, default=default_pref
                )
                if in_app:
                    database.create_user_notification(
                        user_id=uid,
                        event=event,
                        title=title,
                        message=message,
                        link=link,
                    )
                    logger.info("Delivered admin notification '%s' to user '%s'", event, uid)
                if push:
                    self._send_web_push(database, uid, event, data)
            except sqlite3.Error as e:
                logger.warning(
                    "Database error delivering admin notification '%s' to user '%s': %s",
                    event,
                    uid,
                    e,
                )

    def _deliver_user_facing(
        self,
        database: Database,
        owner_user_id: str,
        event: str,
        data: dict[str, Any],
    ) -> None:
        """Delivers user-facing notification to the resource owner."""
        in_app, push = database.get_user_notification_pref(owner_user_id, event)

        # In-app inbox
        if in_app:
            title, message = self.format_notification(event, data)
            link = data.get("link")
            if not link:
                if "issue" in event or data.get("issue_id"):
                    iid = data.get("issue_id") or data.get("id")
                    link = f"#/requests/issues/{iid}" if iid else "#/requests"
                else:
                    link = "#/requests"
            try:
                database.create_user_notification(
                    user_id=owner_user_id,
                    event=event,
                    title=title,
                    message=message,
                    link=link,
                )
                logger.info("Created in-app notification '%s' for user '%s'", event, owner_user_id)
            except Exception as e:
                logger.warning(
                    "Failed to create in-app notification for user '%s' on '%s': %s",
                    owner_user_id,
                    event,
                    e,
                )

        # User's own notification channels
        try:
            user_channels = database.list_notification_channels(
                enabled_only=True, owner_user_id=owner_user_id
            )
        except Exception as e:
            logger.warning("Failed to query user channels for '%s': %s", owner_user_id, e)
            user_channels = []

        for uch in user_channels:
            try:
                ch_events = uch.get("events") or []
                if event not in ch_events:
                    continue
                self._send_to_channel(uch, event, data, allow_lan=False)
                logger.info(
                    "Delivered user notification '%s' to user channel '%s' for user '%s'",
                    event,
                    uch.get("name"),
                    owner_user_id,
                )
            except (httpx.HTTPError, httpx.TimeoutException, smtplib.SMTPException, ValueError) as e:
                logger.warning(
                    "Delivery failed for user channel '%s' (%s) on event '%s': %s",
                    uch.get("name"),
                    uch.get("channel_type"),
                    event,
                    e,
                )
            except Exception as e:
                logger.warning(
                    "Unexpected error delivering to user channel '%s' on event '%s': %s",
                    uch.get("name"),
                    event,
                    e,
                )

        # Web Push
        if push:
            self._send_web_push(database, owner_user_id, event, data)

    def _resolve_database(self, db: Optional[Database]) -> Optional[Database]:
        """Resolves database instance if not explicitly provided."""
        if db is not None:
            return db
        try:
            from trackseerr.api.dependencies import get_db

            return get_db()
        except Exception as e:
            logger.warning("Could not resolve database instance for notification dispatch: %s", e)
            return None

    def _ensure_application_url(self, data: dict[str, Any], database: Database) -> None:
        """Fills application_url from settings or environment if absent."""
        if data.get("application_url"):
            return
        try:
            gen_cfg = database.get_general_settings()
            if gen_cfg.get("application_url"):
                data["application_url"] = gen_cfg["application_url"]
                return
        except Exception as e:
            logger.debug("Could not resolve application_url for notification: %s", e)
        import os

        env_url = (os.getenv("APPLICATION_URL") or os.getenv("APP_URL") or "").strip().rstrip("/")
        if env_url:
            data["application_url"] = env_url

    def _deliver_global_channels(
        self,
        channels: list[dict[str, Any]],
        event: str,
        data: dict[str, Any],
    ) -> None:
        """Delivers notification to global channels."""
        for ch in channels:
            try:
                events = ch.get("events") or []
                if event not in events:
                    continue
                self._send_to_channel(ch, event, data)
                logger.info(
                    "Successfully delivered notification '%s' to channel '%s' (%s)",
                    event,
                    ch.get("name"),
                    ch.get("channel_type"),
                )
            except (httpx.HTTPError, httpx.TimeoutException, smtplib.SMTPException, ValueError) as e:
                logger.warning(
                    "Notification delivery failed for channel '%s' (%s) on event '%s': %s",
                    ch.get("name"),
                    ch.get("channel_type"),
                    event,
                    e,
                )
            except Exception as e:
                logger.warning(
                    "Unexpected error delivering notification to channel '%s' on event '%s': %s",
                    ch.get("name"),
                    event,
                    e,
                )

    def _run_dispatch(
        self,
        event: str,
        data: dict[str, Any],
        db: Optional[Database] = None,
    ) -> None:
        """Worker task executing channel sends in an isolated background thread."""
        database = self._resolve_database(db)
        if database is None:
            return

        self._ensure_application_url(data, database)

        try:
            channels = database.list_notification_channels(enabled_only=True, global_only=True)
        except Exception as e:
            logger.warning("Failed to query notification channels for event '%s': %s", event, e)
            channels = []

        self._deliver_global_channels(channels, event, data)

        # Admin tray delivery: delivered to admins before owner check
        owner_user_id = _owner_user_id(database, data)
        skip_user_ids: set[str] = set()
        if event in USER_FACING_EVENTS and owner_user_id:
            skip_user_ids.add(str(owner_user_id))
        if data.get("actor_user_id"):
            skip_user_ids.add(str(data["actor_user_id"]))

        self._deliver_admin_tray(database, event, data, skip_user_ids)

        # Skip per-user delivery if the actor who caused the event is the owner
        actor_user_id = data.get("actor_user_id")
        if actor_user_id and owner_user_id and str(actor_user_id) == str(owner_user_id):
            logger.debug(
                "Skipping per-user notification for event '%s': actor '%s' is owner",
                event,
                actor_user_id,
            )
            return

        # User-facing events delivery (isolated strictly to owning user)
        if event in USER_FACING_EVENTS and owner_user_id:
            self._deliver_user_facing(database, owner_user_id, event, data)

    def dispatch(
        self,
        event: Union[str, NotificationEvent],
        data: dict[str, Any],
        db: Optional[Database] = None,
    ) -> None:
        """Asynchronously dispatches an event notification to all eligible channels."""
        if is_read_only():
            log_blocked("notification dispatch")
            return

        event_str = event.value if isinstance(event, NotificationEvent) else str(event)
        data_copy = dict(data)
        t = threading.Thread(
            target=self._run_dispatch,
            args=(event_str, data_copy, db),
            daemon=True,
            name=f"Notify-{event_str}",
        )
        t.start()

    def test_channel(
        self,
        channel_type: str,
        config: dict[str, Any],
        allow_lan: bool = True,
        owner_user_id: Optional[str] = None,
    ) -> tuple[bool, str]:
        """Synchronously tests a channel configuration with a synthetic test event."""
        if is_read_only():
            log_blocked("notification channel test")
            return False, "READ_ONLY=1: outbound action blocked"

        synthetic_data = {
            "artist": "TrackSeerr Test Artist",
            "title": "Notification Test Track",
            "album": "Test Album",
            "username": "admin" if owner_user_id is None else "user",
            "item_type": "track",
        }
        import os

        env_url = (os.getenv("APPLICATION_URL") or os.getenv("APP_URL") or "").strip().rstrip("/")
        if env_url:
            synthetic_data["application_url"] = env_url

        dummy_channel = {
            "id": "test-channel",
            "name": "Live Test Channel",
            "channel_type": channel_type,
            "config": config,
            "owner_user_id": owner_user_id,
        }
        try:
            self._send_to_channel(dummy_channel, "test", synthetic_data, allow_lan=allow_lan)
            return True, "Notification sent successfully"
        except (httpx.HTTPError, httpx.TimeoutException, smtplib.SMTPException, ValueError) as e:
            logger.warning("Live test delivery failed for channel type '%s': %s", channel_type, e)
            return False, str(e)
        except Exception as e:
            logger.warning("Unexpected error during live test delivery for '%s': %s", channel_type, e)
            return False, str(e)


# Global notification dispatcher singleton
notification_dispatcher = NotificationDispatcher()

__all__ = [
    "NotificationDispatcher",
    "notification_dispatcher",
    "format_notification",
    "USER_FACING_EVENTS",
]

