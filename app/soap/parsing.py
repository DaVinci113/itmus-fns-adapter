from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from ..utils import local


@dataclass
class Parsed:
    fault_code: str | None = None
    fault_text: str | None = None
    processing_status: str | None = None      # PROCESSING / COMPLETED / FAILED
    message_id: str | None = None             # SendMessageResponse
    application_id: str | None = None         # PostBindPartnerWithPhoneResponse/Id
    result: str | None = None                 # GetBindPartnerStatusResponse/Result
    inn: str | None = None
    permissions: list[str] = field(default_factory=list)
    consideration_date: str | None = None
    business_method: str | None = None
    platform_error_code: str | None = None    # SmzPlatformError/Code
    platform_error_text: str | None = None


def _find(el, name: str):
    for node in el.iter():
        if local(node.tag) == name:
            return node
    return None


def _text(el, name: str) -> str | None:
    node = _find(el, name)
    if node is None or node.text is None:
        return None
    return node.text.strip() or None


def parse(xml_text: str) -> Parsed:
    """Namespace-agnostic разбор: устойчив к префиксам и версиям схемы."""
    root = ET.fromstring(xml_text)
    p = Parsed()
    body = _find(root, "Body")
    scope = body if body is not None else root

    fault = _find(scope, "Fault")
    if fault is not None:
        p.fault_code = _text(fault, "faultcode")
        p.fault_text = _text(fault, "faultstring")
        detail = _find(fault, "detail")
        if detail is not None:
            extra = " ".join(t.strip() for t in detail.itertext() if t.strip())
            if extra:
                p.fault_text = f"{p.fault_text or ''} | {extra}".strip(" |")
        return p

    p.message_id = _text(scope, "MessageId")
    p.processing_status = _text(scope, "ProcessingStatus")

    message = _find(scope, "Message")
    if message is not None and len(message):
        biz = message[0]
        p.business_method = local(biz.tag)
        if p.business_method == "PostBindPartnerWithPhoneResponse":
            p.application_id = _text(biz, "Id")
        elif p.business_method == "GetBindPartnerStatusResponse":
            p.result = _text(biz, "Result") or _text(biz, "RequestStatus")
            p.inn = _text(biz, "Inn")
            p.permissions = [(e.text or "").strip() for e in biz.iter()
                             if local(e.tag) == "Permissions" and e.text]
            p.consideration_date = (_text(biz, "ConsiderationDate")
                                    or _text(biz, "DecisionDate")
                                    or _text(biz, "ProcessingTime"))
        elif p.business_method == "SmzPlatformError":
            p.platform_error_code = _text(biz, "Code")
            p.platform_error_text = _text(biz, "Message")
    return p
