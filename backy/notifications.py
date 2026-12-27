import os
import re
import traceback
import resend
from django.conf import settings
from django.utils import timezone
from django.utils.html import escape

BRAND_NAME = getattr(settings, "PLATFORM_NAME", "Growth Assets Limited")
DASHBOARD_URL = getattr(
    settings, "DASHBOARD_URL", "https://growthassetslimited.com/dashboard"
)
# Optional: set EMAIL_LOGO_URL in settings.py to a hosted PNG/JPG (best for Outlook desktop)
LOGO_URL = getattr(settings, "EMAIL_LOGO_URL", "").strip()


def _get_resend_api_key() -> str:
    key = getattr(settings, "RESEND_API_KEY", "") or os.getenv("RESEND_API_KEY", "")
    resend.api_key = key
    return key


def _get_sender_email() -> str:
    return getattr(settings, "DEFAULT_FROM_EMAIL", "support@growthassetslimited.com")


def _logo_html() -> str:
    if LOGO_URL:
        return (
            f'<img src="{escape(LOGO_URL)}" alt="{escape(BRAND_NAME)} logo" '
            f'width="38" height="38" style="display:block;border-radius:8px;border:0;" />'
        )
    return (
        '<div style="width:38px;height:38px;border-radius:9px;'
        'background:rgba(16,185,129,0.14);border:1px solid rgba(52,211,153,0.35);'
        'text-align:center;line-height:38px;">'
        '<svg viewBox="0 0 36 36" width="24" height="24" fill="none" '
        'style="vertical-align:middle;" aria-hidden="true">'
        '<path d="M6 30H30" stroke="#A7F3D0" stroke-width="1.5" stroke-linecap="round"/>'
        '<rect x="8" y="21" width="4.5" height="8" rx="1" fill="#34D399" fill-opacity=".65"/>'
        '<rect x="16" y="16" width="4.5" height="13" rx="1" fill="#34D399" fill-opacity=".85"/>'
        '<rect x="24" y="11" width="4.5" height="18" rx="1" fill="#34D399"/>'
        '<path d="M7 19L14.5 13.5L20.5 16L29 7M23 7H29V13" '
        'stroke="#ECFDF5" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>'
        "</svg></div>"
    )


def _infer_badge(subject: str, message: str):
    text = f"{subject} {message}".upper()
    if any(word in text for word in ("APPROVED", "CONFIRMED", "COMPLETED", "SUCCESS")):
        return "Confirmed", "emerald"
    if any(word in text for word in ("REJECTED", "FAILED", "CANCELLED")):
        return "Rejected", "rose"
    if any(word in text for word in ("PENDING", "SUBMITTED", "RECEIVED")):
        return "Pending", "amber"
    return "Notification", "slate"


def _format_message_html(message: str) -> str:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", message.strip()) if p.strip()]
    html_parts = []
    for p in paragraphs:
        safe = escape(p).replace("\n", "<br />")
        html_parts.append(
            f'<p style="margin:0 0 14px;font-size:14px;line-height:1.65;color:#cbd5e1;">{safe}</p>'
        )
    return "".join(html_parts)


def build_branded_email_html(
    *,
    title: str,
    message: str,
    badge_text: str = "Notification",
    badge_tone: str = "emerald",
    details=None,
    cta_label: str = "Open Dashboard",
    cta_url: str = DASHBOARD_URL,
    subtitle: str = "Account & Transaction Notice",
    support_email: str = "support@growthassetslimited.com",
) -> str:
    tone_map = {
        "emerald": ("#064e3b", "#6ee7b7", "rgba(16,185,129,0.35)"),
        "amber": ("#451a03", "#fcd34d", "rgba(245,158,11,0.35)"),
        "rose": ("#4c0519", "#fda4af", "rgba(244,63,94,0.35)"),
        "slate": ("#1e293b", "#cbd5e1", "rgba(148,163,184,0.35)"),
    }
    bg_badge, fg_badge, border_badge = tone_map.get(badge_tone, tone_map["emerald"])

    rows_html = ""
    if details:
        for label, value in details:
            rows_html += (
                "<tr>"
                f'<td style="padding:10px 14px;border-bottom:1px solid #1e293b;'
                f'color:#94a3b8;font-size:13px;width:36%;">{escape(str(label))}</td>'
                f'<td style="padding:10px 14px;border-bottom:1px solid #1e293b;'
                f'color:#f8fafc;font-size:13px;font-weight:600;'
                f'font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;'
                f'word-break:break-word;">{escape(str(value))}</td>'
                "</tr>"
            )

    details_block = (
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        f'style="margin:18px 0;background:#0b1220;border:1px solid #1e293b;'
        f'border-radius:10px;overflow:hidden;">{rows_html}</table>'
        if rows_html
        else ""
    )

    cta_block = (
        f'<div style="margin-top:24px;">'
        f'<a href="{escape(cta_url)}" style="display:inline-block;'
        f'background:#10b981;color:#022c22;text-decoration:none;'
        f'font-weight:700;font-size:12px;letter-spacing:0.06em;'
        f'text-transform:uppercase;padding:12px 22px;border-radius:7px;">'
        f"{escape(cta_label)}</a></div>"
        if cta_url
        else ""
    )

    year = timezone.now().year
    preview = escape(message.replace("\n", " ")[:140])

    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width,initial-scale=1" />
    <title>{escape(title)}</title>
  </head>
  <body style="margin:0;padding:0;background:#0b1220;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#e2e8f0;">
    <span style="display:none;max-height:0;overflow:hidden;opacity:0;">{preview}</span>
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#0b1220;padding:28px 14px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:600px;background:#111a2b;border:1px solid #1e293b;border-radius:14px;overflow:hidden;">
            <tr>
              <td style="padding:20px 24px;background:#0f172a;border-bottom:1px solid #1e293b;">
                <table role="presentation" width="100%" cellspacing="0" cellpadding="0">
                  <tr>
                    <td style="width:48px;vertical-align:middle;">{_logo_html()}</td>
                    <td style="vertical-align:middle;padding-left:10px;">
                      <div style="font-size:15px;font-weight:700;color:#ffffff;letter-spacing:0.01em;">{escape(BRAND_NAME)}</div>
                      <div style="font-size:11px;color:#64748b;letter-spacing:0.08em;text-transform:uppercase;">{escape(subtitle)}</div>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>
            <tr>
              <td style="padding:26px 24px;">
                <span style="display:inline-block;padding:4px 10px;border-radius:999px;background:{bg_badge};color:{fg_badge};border:1px solid {border_badge};font-size:11px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;">
                  {escape(badge_text)}
                </span>
                <h1 style="margin:14px 0 16px;font-size:20px;line-height:1.35;color:#ffffff;font-weight:700;">
                  {escape(title)}
                </h1>
                {_format_message_html(message)}
                {details_block}
                {cta_block}
              </td>
            </tr>
            <tr>
              <td style="padding:16px 24px;background:#0f172a;border-top:1px solid #1e293b;font-size:12px;line-height:1.6;color:#64748b;">
                <div>This automated notice was sent by {escape(BRAND_NAME)}. Need help? Reply to this email or contact {escape(support_email)}.</div>
                <div style="margin-top:6px;">&copy; {year} {escape(BRAND_NAME)}. All rights reserved.</div>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>"""


def send_admin_alert(title: str, message: str, priority: str = "default", tags: str = "bell"):
    try:
        api_key = _get_resend_api_key()
        admin_email = getattr(settings, "ADMIN_ALERT_EMAIL", "")
        sender_email = _get_sender_email()

        if admin_email and api_key:
            badge_tone = "amber" if priority == "urgent" else "slate"
            html_body = build_branded_email_html(
                title=title,
                message=message,
                badge_text="Admin Alert",
                badge_tone=badge_tone,
                subtitle="Internal Operations Alert",
                cta_label="Open Admin Dashboard",
                cta_url=DASHBOARD_URL.replace("/dashboard", "/admin/dashboard"),
                support_email=sender_email,
            )
            resend.Emails.send({
                "from": f"{BRAND_NAME} <{sender_email}>",
                "to": [admin_email],
                "subject": f"[{BRAND_NAME} Alert] {title}",
                "text": message,
                "html": html_body,
            })
        else:
            print("=== RESEND WARNING: Missing ADMIN_ALERT_EMAIL or RESEND_API_KEY ===")
    except Exception:
        print("=== RESEND ERROR ===")
        traceback.print_exc()


def send_user_email(
    to_email: str,
    subject: str,
    message: str,
    *,
    title: str = None,
    badge_text: str = None,
    badge_tone: str = None,
    details=None,
    cta_label: str = "Open Dashboard",
    cta_url: str = DASHBOARD_URL,
) -> bool:
    if not to_email:
        return False

    try:
        api_key = _get_resend_api_key()
        sender_email = _get_sender_email()

        if not api_key:
            print("=== USER RESEND WARNING: Missing RESEND_API_KEY ===")
            return False

        inferred_text, inferred_tone = _infer_badge(subject, message)
        html_body = build_branded_email_html(
            title=title or subject,
            message=message,
            badge_text=badge_text or inferred_text,
            badge_tone=badge_tone or inferred_tone,
            details=details,
            cta_label=cta_label,
            cta_url=cta_url,
            support_email=sender_email,
        )

        response = resend.Emails.send({
            "from": f"{BRAND_NAME} <{sender_email}>",
            "to": [to_email],
            "reply_to": sender_email,
            "subject": subject,
            "text": message,
            "html": html_body,
        })
        print(f"User email sent to {to_email}: {response}")
        return True
    except Exception:
        print(f"=== USER RESEND ERROR ({to_email}) ===")
        traceback.print_exc()
        return False