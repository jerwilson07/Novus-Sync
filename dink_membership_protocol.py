"""Versioned HMAC envelope for the private Dink membership transport."""
import hashlib
import hmac
import json
import re
import time

PATH="/internal/dink/membership/v1"
MAX_REQUEST=1024
MAX_RESPONSE=128*1024
WINDOW=30

def sign(key, purpose, body):
    if not isinstance(key,bytes) or len(key)<32:
        raise ValueError("Dedicated transport key required")
    if purpose not in (b"request",b"response"):
        raise ValueError("Invalid purpose")
    return hmac.new(key,b"novus-dink-membership-v1\0"+purpose+b"\0"+body,hashlib.sha256).hexdigest()

def encode(data):
    return json.dumps(data,sort_keys=True,separators=(",",":"),allow_nan=False).encode("utf-8")

def unique(pairs):
    result={}
    for k,v in pairs:
        if k in result:
            raise ValueError("Duplicate key")
        result[k]=v
    return result

def reject(_):
    raise ValueError("Nonfinite number")

def verify(key,purpose,body,signature,limit):
    if not isinstance(body,bytes) or not 0<len(body)<=limit:
        raise ValueError("Invalid envelope length")
    if not isinstance(signature,str) or not re.fullmatch("[a-f0-9]{64}",signature):
        raise ValueError("Invalid signature")
    if not hmac.compare_digest(sign(key,purpose,body),signature):
        raise ValueError("Invalid signature")
    value=json.loads(body.decode("utf-8"),object_pairs_hook=unique,parse_constant=reject)
    if not isinstance(value,dict):
        raise ValueError("Invalid envelope")
    return value

def request_fields(data,now=None):
    now=int(time.time()) if now is None else now
    if set(data)!={"nonce","issued_at"} or not isinstance(data["nonce"],str) or not re.fullmatch("[a-f0-9]{64}",data["nonce"]):
        raise ValueError("Invalid request")
    if type(data["issued_at"]) is not int or abs(now-data["issued_at"])>WINDOW:
        raise ValueError("Expired request")
    return data["nonce"]

def response_fields(data,nonce,now=None):
    now=int(time.time()) if now is None else now
    if set(data)!={"nonce","issued_at","snapshot"} or data["nonce"]!=nonce:
        raise ValueError("Mismatched response")
    if type(data["issued_at"]) is not int or abs(now-data["issued_at"])>WINDOW:
        raise ValueError("Expired response")
    return data["snapshot"]
