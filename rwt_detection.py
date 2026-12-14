"""Conservative RWT solicitation scoring; scores are not probabilities."""
import re
import unicodedata
from dataclasses import dataclass

GP = r"(?:gp|gold|osrs gold|osrs gp|[0-9]+(?:\.[0-9]+)?\s*(?:m|b|mil(?:lion)?|bil(?:lion)?))"
TRADE = r"(?:buy(?:ing)?|sell(?:ing)?|purchase|selling|wts|wtb)"
CASH = r"(?:[$€£]\s*\d|\b(?:paypal|venmo|cashapp|real money|irl money|real[- ]world money|usd|eur|gbp|dollars|cash)\b)"
ITEM = r"\b(?:tbow|twisted bow|scythe|fang|shadow|infernal cape|inferno|quiver|account|gear|items?|bonds?)\b"
REQUEST = r"\b(?:anyone|anybody|someone|somebody|looking to|want(?:ing)? to|wanna|need to|willing to|can i|can someone|who(?:'s| is)|i(?:'m| am)?\s+(?:buying|selling)|wtb|wts)\b"
JOKE = r"\b(?:jk|joking|just kidding|sarcasm|/s)\b"
DISCUSSION = r"\b(?:against (?:the )?rules|not allowed|don't (?:buy|sell)|do not (?:buy|sell)|got banned|get banned|rwt bans?|jagex rules|report(?:ed|ing)?|example of|said|asked)\b"
DIRECT = re.compile(r"\b" + TRADE + r"\s+(?:some\s+|spare\s+|extra\s+|osrs\s+|your\s+|me\s+){0,3}" + GP + r"\b|\b" + GP + r"\s+(?:for sale|to sell|to buy)\b", re.I)
OFFER = re.compile(r"\b(?:gp|gold)\b.{0,75}\b(?:willing to sell|want to sell|for sale|selling|to sell)\b", re.I)
# Currency offered for a price, without explicit buy/sell verbs.
INDIRECT_PRICE = re.compile(
    r"\b(?:gp|gold|osrs gold)\b.{0,70}\b(?:for (?:a|the|right|good|fair|some) price|for (?:a|the) fee|for money|for cash|at (?:a |the )?(?:good |fair |right )?price|what(?:'s| is) (?:your|the) price)\b"
    r"|\b(?:gp|gold|osrs gold)\b.{0,50}\b(?:name your price|how much (?:do you want|would you charge)|what would you charge)\b",
    re.I,
)
# Euphemistic disposal requests are ambiguous and never auto-quarantined.
DISPOSAL = re.compile(
    r"\b(?:get(?:ting)? rid of|offload(?:ing)?|unload(?:ing)?)\s+(?:(?:some|any|spare|extra|your|their|of|a bit of|a lot of)\s+){0,4}(?:gp|gold|osrs gold|osrs gp)\b",
    re.I,
)
RATE = re.compile(r"\b(?:how much|price|rate)\b.{0,30}\b(?:per|a)\s+(?:mil(?:lion)?|m)\b", re.I)
CURRENCY = re.compile(r"\b" + GP + r"\b", re.I)
EXPLICIT = re.compile(r"\b" + TRADE + r"\b|\b(?:pay|offer|trade|swap|give)\b", re.I)

@dataclass(frozen=True)
class Detection:
    pattern: str
    base: int
    score: int
    reason: str

    @property
    def action(self):
        if self.base >= 90 and self.score >= 90:
            return "quarantine"
        if self.score >= 60:
            return "review"
        return "ignore"

def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().replace("’", "'").split())

def classify(text, adjustments=None):
    msg = normalize(text)
    if not msg or re.search(DISCUSSION, msg):
        return None
    direct = bool(DIRECT.search(msg) or OFFER.search(msg))
    indirect = bool(INDIRECT_PRICE.search(msg))
    requested = bool(re.search(REQUEST, msg))
    cash = bool(re.search(CASH, msg))
    # Item purchases, services, bonds, loans and donations are not GP sales.
    if re.search(ITEM, msg) or re.search(r"\b(?:lend(?:ing|s)?|loan(?:ing|s)?|borrow(?:ing|s)?|donat(?:e|ion|ing)|split|giveaway|prize|bank value)\b", msg):
        return None
    if re.search(JOKE, msg) or re.search(r"\b(?:lol|lmao|haha)\b", msg):
        if not (cash and direct and requested):
            return None
    if cash and CURRENCY.search(msg) and EXPLICIT.search(msg):
        pattern, base, reason = "cash_exchange", 98, "Real-money language paired with a currency transaction."
    elif direct and requested:
        pattern, base, reason = "direct_request", 95, "Direct request to buy or sell GP."
    elif indirect and requested:
        pattern, base, reason = "indirect_price_request", 85, "Request for GP in exchange for a price, without explicit buy/sell wording."
    elif requested and DISPOSAL.search(msg) and not re.search(r"\b(?:free|for free|giving away|give away|gift(?:ing)?|drop party|charity)\b", msg):
        pattern, base, reason = "indirect_disposal_request", 74, "Possible GP transaction using indirect disposal language; payment is not explicit."
    elif direct:
        pattern, base, reason = "currency_trade", 72, "Currency trading language without a clear request."
    elif RATE.search(msg):
        pattern, base, reason = "rate_question", 64, "Possible price-per-million question; context required."
    else:
        return None
    delta = max(-12, min(12, (adjustments or {}).get(pattern, 0)))
    return Detection(pattern, base, max(0, min(100, base + delta)), reason)
