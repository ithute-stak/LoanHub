"""Dedicated signed, synthetic-only IthutePay repayment preview client.

No live loan lookup, repayment posting, provider call, scheduler or public route.
Only explicitly fabricated fixtures may be passed to this module.
"""
from datetime import date, datetime
from zoneinfo import ZoneInfo
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re
import secrets
import time
from urllib.parse import urlsplit
from uuid import UUID

import httpx

PATH="/api/v1/payments/collections/loan-repayment-preview"
MAX_MINOR=9999999999
FLAGS=("balance_verified","mandate_verified","idempotency_reserved","provider_certified",
       "dispatch_enabled","posting_enabled","retry_authorized","execution_authorized")


class PreviewError(ValueError):
    pass


@dataclass(frozen=True)
class SyntheticRepayment:
    loan_reference: str
    installment_reference: str
    snapshot_version: int
    outstanding_minor: int
    installment_remaining_minor: int
    requested_minor: int
    mandate_remaining_minor: int
    mandate_maximum_minor: int
    partial_amount_allowed: bool
    prior_attempt: str
    mandate_state: str
    due_on: date

    def payload(self):
        for ref in (self.loan_reference,self.installment_reference):
            if not isinstance(ref,str) or not re.fullmatch(r"fixture-[A-Za-z0-9_.-]{1,56}",ref):
                raise PreviewError("Explicit synthetic fixture references required")
        if type(self.snapshot_version) is not int or not 0<=self.snapshot_version<=2147483647:
            raise PreviewError("Invalid version")
        for amount in (self.outstanding_minor,self.installment_remaining_minor,self.requested_minor,
                       self.mandate_remaining_minor,self.mandate_maximum_minor):
            if type(amount) is not int or not 0<=amount<=MAX_MINOR:
                raise PreviewError("Invalid minor-unit amount")
        if not self.requested_minor or not self.mandate_maximum_minor or type(self.partial_amount_allowed) is not bool:
            raise PreviewError("Invalid requested amount or fixture permission")
        if self.prior_attempt not in ("none","pending","unknown","reported_approved","declined","reconciled_unpaid","reconciled_paid"):
            raise PreviewError("Invalid attempt state")
        if self.mandate_state not in ("active","revoked","expired","unverified") or type(self.due_on) is not date:
            raise PreviewError("Invalid mandate or date")
        return {**self.__dict__,"due_on":self.due_on.isoformat(),"currency":"LSL","confirm_synthetic_only":True}


@dataclass(frozen=True)
class PreviewConfiguration:
    merchant_id: str
    application_id: str
    api_key: str=field(repr=False)
    origin: str="https://api.pay.ithute.co.ls"
    enabled: bool=False

    def validate(self):
        if self.enabled is not True:
            raise PreviewError("Repayment preview disabled")
        for value in (self.merchant_id,self.application_id):
            try:
                if not isinstance(value,str) or str(UUID(value))!=value or not UUID(value).int:
                    raise ValueError()
            except (ValueError,TypeError,AttributeError):
                raise PreviewError("Invalid dedicated application binding") from None
        if not isinstance(self.api_key,str) or not re.fullmatch(r"ipb_test_[A-Za-z0-9_-]{24,128}",self.api_key):
            raise PreviewError("Dedicated test key required")
        try:
            url=urlsplit(self.origin)
            if (url.scheme!="https" or not url.hostname or url.username is not None or url.password is not None
                    or url.port not in (None,443) or url.path not in ("","/") or url.query or url.fragment
                    or url.hostname!="api.pay.ithute.co.ls"):
                raise ValueError()
        except (ValueError,TypeError,AttributeError):
            raise PreviewError("Invalid approved IthutePay HTTPS origin") from None


def _json(value):
    return json.dumps(value,sort_keys=True,separators=(",",":")).encode()


def signed_headers(key,body,*,timestamp,nonce):
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,128}",nonce) or type(timestamp) is not int:
        raise PreviewError("Invalid request identity")
    canonical=f"{timestamp}\n{nonce}\nPOST\n{PATH}\n{hashlib.sha256(body).hexdigest()}".encode()
    return {"Authorization":"Bearer "+key,"X-IPB-Timestamp":str(timestamp),"X-IPB-Nonce":nonce,
        "X-IPB-Signature":hmac.new(key.encode(),canonical,hashlib.sha256).hexdigest(),
        "Content-Type":"application/json","Accept-Encoding":"identity"}


def expected_response(snapshot,config,today):
    p=snapshot.payload()
    amount=0
    if p["prior_attempt"] in ("pending","unknown","reported_approved"):
        outcome="reconcile_original"
    elif p["mandate_state"]!="active":
        outcome="mandate_unavailable"
    elif not p["outstanding_minor"] or not p["installment_remaining_minor"]:
        outcome="nothing_due"
    elif p["prior_attempt"]=="reconciled_paid":
        outcome="refresh_loan_balance"
    elif p["prior_attempt"]!="none":
        outcome="retry_not_authorized"
    elif snapshot.due_on!=today:
        outcome="outside_due_date"
    else:
        cap=min(p[k] for k in ("requested_minor","outstanding_minor","installment_remaining_minor",
            "mandate_remaining_minor","mandate_maximum_minor"))
        if not cap:
            outcome="mandate_limit_reached"
        elif cap<p["requested_minor"] and not p["partial_amount_allowed"]:
            outcome="amount_change_requires_permission"
        else:
            amount=cap
            outcome="offline_plan_prepared"
    canonical=_json({"schema":1,"merchant_id":config.merchant_id,"application_id":config.application_id,
        "as_of":today.isoformat(),"snapshot":p})
    return {"schema_version":1,"source":"caller_supplied_synthetic_snapshot","currency":"LSL",
        "snapshot_version":snapshot.snapshot_version,"as_of":today.isoformat(),"outcome":outcome,
        "planned_minor":amount,"snapshot_fingerprint":hashlib.sha256(canonical).hexdigest(),
        **dict.fromkeys(FLAGS,False)}


def verify_response(value,snapshot,config,today):
    expected=expected_response(snapshot,config,today)
    if not isinstance(value,dict) or set(value)!=set(expected):
        raise PreviewError("Unexpected response contract")
    for key,want in expected.items():
        got=value[key]
        if type(got) is not type(want) or (not hmac.compare_digest(got,want) if key=="snapshot_fingerprint" else got!=want):
            raise PreviewError("Response binding or non-posting safety mismatch")
    return expected


def _unique(pairs):
    result={}
    for key,value in pairs:
        if key in result:
            raise PreviewError("Duplicate response field")
        result[key]=value
    return result


def perform_fixture_preview(snapshot,*,config):
    if type(config) is not PreviewConfiguration or type(snapshot) is not SyntheticRepayment:
        raise PreviewError("Dedicated synthetic configuration and fixture required")
    config.validate()
    body=_json(snapshot.payload())
    today=datetime.now(ZoneInfo("Africa/Maseru")).date()
    headers=signed_headers(config.api_key,body,timestamp=int(time.time()),nonce=secrets.token_urlsafe(32))
    try:
        with httpx.Client(timeout=5,follow_redirects=False,trust_env=False) as client:
            with client.stream("POST",config.origin.rstrip("/")+PATH,content=body,headers=headers) as response:
                if response.status_code!=200 or response.headers.get("content-encoding","identity")!="identity":
                    raise PreviewError("Repayment preview unavailable")
                raw=bytearray()
                for chunk in response.iter_raw():
                    if len(raw)+len(chunk)>16384:
                        raise PreviewError("Preview response exceeds limit")
                    raw.extend(chunk)
        value=json.loads(raw,object_pairs_hook=_unique)
    except (httpx.HTTPError,ValueError):
        raise PreviewError("Repayment preview failed") from None
    return verify_response(value,snapshot,config,today)
