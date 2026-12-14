"""Private, short-lived enrollment assertions. Never expose these to users or logs."""
import hashlib
import hmac
import json
import re
import secrets
import time

MAX_AGE = 60
DOMAIN = b"novus-dink-enrollment-v1\0"

def _key(key):
    if not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("Dedicated enrollment key required")
    return key

def _id(value):
    return type(value) is int and 0 < value < 2**63

def _signature(key, raw):
    return hmac.new(_key(key), DOMAIN + raw, hashlib.sha256).hexdigest()

def mint(key, *, actor_id, wom_id, rotate=False, now=None):
    if not _id(actor_id) or not _id(wom_id) or type(rotate) is not bool:
        raise ValueError("Invalid enrollment identity")
    now = int(time.time()) if now is None else now
    if type(now) is not int:
        raise ValueError("Invalid clock")
    data = {"actor_id": actor_id, "wom_id": wom_id, "rotate": rotate,
            "issued_at": now, "nonce": secrets.token_hex(32)}
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")
    return raw, _signature(key, raw)

def verify(key, raw, signature, *, actor_id, now=None):
    now = int(time.time()) if now is None else now
    if (not _id(actor_id) or not isinstance(raw, bytes) or not 0 < len(raw) <= 1024
            or not isinstance(signature, str) or not re.fullmatch("[a-f0-9]{64}", signature)
            or not hmac.compare_digest(_signature(key, raw), signature)):
        raise ValueError("Invalid enrollment assertion")
    data = json.loads(raw.decode("ascii"))
    if (not isinstance(data, dict) or set(data) != {"actor_id", "wom_id", "rotate", "issued_at", "nonce"}
            or not _id(data["actor_id"]) or data["actor_id"] != actor_id or not _id(data["wom_id"])
            or type(data["rotate"]) is not bool or type(data["issued_at"]) is not int
            or type(now) is not int or not 0 <= now - data["issued_at"] <= MAX_AGE
            or not isinstance(data["nonce"], str) or not re.fullmatch("[a-f0-9]{64}", data["nonce"])):
        raise ValueError("Invalid or expired enrollment assertion")
    return data

REDEEM_PATH = "/internal/dink/enroll/v1"

def setup_response(key, proof, url):
    if not isinstance(url, str) or len(url) > 512 or not url.startswith("https://"):
        raise ValueError("Invalid setup response")
    body = json.dumps({"nonce":proof["nonce"],"actor_id":proof["actor_id"],
                       "webhook_url":url},sort_keys=True,separators=(",",":")).encode("ascii")
    return body, hmac.new(_key(key), DOMAIN+b"response\0"+body,hashlib.sha256).hexdigest()

def verify_setup_response(key, proof, body, signature):
    if (not isinstance(body, bytes) or not 0<len(body)<=1024 or
            not isinstance(signature,str) or not re.fullmatch("[a-f0-9]{64}",signature)):
        raise ValueError("Invalid setup response")
    expected=hmac.new(_key(key),DOMAIN+b"response\0"+body,hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected,signature):
        raise ValueError("Invalid setup signature")
    result=json.loads(body.decode("ascii"))
    if (not isinstance(result,dict) or set(result)!={"nonce","actor_id","webhook_url"}
            or result["nonce"]!=proof["nonce"] or result["actor_id"]!=proof["actor_id"]
            or not isinstance(result["webhook_url"],str)):
        raise ValueError("Mismatched setup response")
    return {"webhook_url":result["webhook_url"]}
