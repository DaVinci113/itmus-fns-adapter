from __future__ import annotations

from xml.sax.saxutils import escape

NS_S = "http://schemas.xmlsoap.org/soap/envelope/"
NS_A = "urn://x-artefacts-gnivc-ru/inplat/servin/OpenApiAsyncMessageConsumerService/types/1.0"
NS_F = "urn://x-artefacts-gnivc-ru/ais3/SMZ/SmzPartnersIntegrationService/types/1.0"


def _envelope(body: str) -> str:
    return (f'<s:Envelope xmlns:s="{NS_S}" xmlns:a="{NS_A}" xmlns:f="{NS_F}">'
            f"<s:Body>{body}</s:Body></s:Envelope>")


def send_bind(phone: str, permissions: list[str]) -> str:
    perms = "".join(f"<f:Permissions>{escape(p)}</f:Permissions>" for p in permissions)
    return _envelope(
        "<a:SendMessageRequest><a:Message>"
        "<f:PostBindPartnerWithPhoneRequest>"
        f"<f:Phone>{escape(phone)}</f:Phone>{perms}"
        "</f:PostBindPartnerWithPhoneRequest>"
        "</a:Message></a:SendMessageRequest>")


def get_message(message_id: str) -> str:
    return _envelope(
        f"<a:GetMessageRequest><a:MessageId>{escape(message_id)}</a:MessageId></a:GetMessageRequest>")


def send_status(application_id: str) -> str:
    """GetBindPartnerStatusRequest — бизнес-метод внутри транспортной SendMessageRequest.

    Формат сверен с эмулятором: отдельной транспортной операции GetBindPartnerStatusRequest
    нет (Fault «Неизвестная транспортная операция»), ответ приходит через GetMessageRequest.
    """
    return _envelope(
        "<a:SendMessageRequest><a:Message>"
        f"<f:GetBindPartnerStatusRequest><f:Id>{escape(application_id)}</f:Id></f:GetBindPartnerStatusRequest>"
        "</a:Message></a:SendMessageRequest>")
