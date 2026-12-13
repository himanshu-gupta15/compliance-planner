"""Source of eval/scenarios.jsonl (edit here, then run: python scripts/make_scenarios.py).

Key points are AND-of-OR term groups matched (case-insensitive substring) in the given
answer section. Terms are word stems so paraphrases still match ("empanel" matches
"empanelled", "empanelment"). expected_docs patterns are matched against the file name,
circular number and subject of each indexed document; run `planner eval-check` after
ingesting to confirm every pattern resolves.
"""
import json
from pathlib import Path

SEBI_ALGO = {"doc": "2025/0000013", "why": "SEBI circular of 4 Feb 2025: safer participation of retail investors in algorithmic trading"}
NSE_STD = {"doc": "NSE/INVG/67858", "why": "NSE implementation standards for the retail algo framework"}
SEBI_2012 = {"doc": "CIR/MRD/DP/09/2012", "why": "SEBI broad guidelines on algorithmic trading (2012)"}
RA = {"doc": "research analyst", "why": "Research Analyst regulations / circulars"}

API_KEY = ["api key", "api-key", "apikey"]
STATIC_IP = ["static ip", "whitelist", "white list"]
EMPANEL = ["empanel"]
OPS = ["orders per second", "order per second", "ops"]
REGISTER = ["regist"]
TAG = ["tag", "unique identifier", "algo id", "unique id"]
BLACK = ["black box", "black-box", "blackbox"]
WHITE = ["white box", "white-box", "whitebox"]

def kp(i, section, desc, *groups):
    return {"id": f"K{i}", "section": section, "desc": desc, "match": [list(g) for g in groups]}

S = []
def add(id, category, scenario, key_points, docs):
    S.append({"id": id, "category": category, "scenario": scenario, "key_points": key_points, "expected_docs": docs})

# ------------------------------------------------------------------ plan
add("S01", "plan", "A stockbroker wants to let its retail clients run their own Python strategies through its trading API. What must it do?", [
    kp(1, "plan", "API access only via unique, client-specific API key", API_KEY, ["unique", "specific"]),
    kp(2, "plan", "static IP whitelisting for API access", STATIC_IP),
    kp(3, "any", "client algos above the exchange OPS threshold must be registered with the exchange via the broker", OPS, REGISTER),
    kp(4, "plan", "algo orders tagged with exchange-provided identifier", TAG),
    kp(5, "any", "broker remains responsible / principal", ["broker"], ["responsib", "principal", "accountab"]),
], [SEBI_ALGO, NSE_STD])

add("S02", "plan", "A research analyst wants to sell a strategy whose logic is hidden from subscribers and that places orders for them automatically, through several brokers. How can this be done compliantly?", [
    kp(1, "any", "black-box algos require Research Analyst registration", BLACK, ["research analyst"]),
    kp(2, "plan", "maintain a research report for each black-box algo", ["research report"]),
    kp(3, "plan", "empanelment with the exchange as algo provider", EMPANEL),
    kp(4, "any", "algo provider acts as agent of each broker; broker gets exchange approval", ["broker"], ["agent", "approv"]),
    kp(5, "any", "change in logic needs fresh registration/approval", ["change", "modif"], ["fresh", "re-regist", "new regist", "again", "approv"]),
], [SEBI_ALGO])

add("S10", "plan", "A stock broker wants to offer its own in-house execution algorithms (like TWAP and VWAP) to its retail clients. What approvals and controls are required?", [
    kp(1, "plan", "exchange approval for each algo", ["exchange"], ["approv", "permission"]),
    kp(2, "plan", "orders tagged with unique algo identifier", TAG),
    kp(3, "any", "logic disclosed: white box classification", WHITE + ["logic is disclosed", "replicable", "disclosed"]),
], [SEBI_ALGO])

add("S11", "plan", "A technology company wants to become an algo provider that supplies strategies to clients of several stock brokers. What does it have to do before it can go live?", [
    kp(1, "plan", "empanelment with the exchange", EMPANEL, ["exchange"]),
    kp(2, "any", "acts as agent of the stock broker", ["agent"]),
    kp(3, "plan", "each algo approved / registered through the broker with the exchange", ["algo"], ["approv", "regist"]),
], [SEBI_ALGO, NSE_STD])

add("S12", "plan", "A retail investor has written an algo that sends about 25 orders per second. Can she use it with her broker's API, and what is needed?", [
    kp(1, "any", "above the OPS threshold the algo must be registered", OPS + ["threshold"], REGISTER),
    kp(2, "plan", "registration goes through the broker to the exchange", ["broker"], ["exchange"]),
    kp(3, "any", "unique API key / static IP conditions apply", API_KEY + STATIC_IP),
], [SEBI_ALGO, NSE_STD])

add("S13", "plan", "A broker asks what risk controls it must have in place for algo orders coming through its API, including the ability to stop a misbehaving algo.", [
    kp(1, "plan", "kill switch", ["kill switch", "kill-switch"]),
    kp(2, "any", "broker-level checks/controls on algo orders", ["risk", "check", "control"]),
], [SEBI_ALGO, NSE_STD])

add("S14", "plan", "Who handles investor complaints when a client loses money because an empanelled algo provider's strategy misbehaved, and what must the broker set up for that?", [
    kp(1, "any", "broker responsible for grievances on algos offered", ["grievance", "complaint"]),
    kp(2, "any", "broker is principal / responsible for the algo provider", ["broker"], ["responsib", "principal", "accountab"]),
], [SEBI_ALGO])

add("S15", "plan", "An investor wants his self-developed algo to also trade for his wife and his dependent father through their own accounts. Is that possible and under what conditions?", [
    kp(1, "any", "self-developed algo may extend to family", ["family", "spouse", "dependent"]),
    kp(2, "any", "registration/threshold conditions still apply", REGISTER + OPS + ["threshold"]),
], [SEBI_ALGO])

add("S16", "plan", "A trading platform (not a broker) wants to let users connect strategies built on its website to their broker accounts. How can it operate compliantly?", [
    kp(1, "plan", "platform must be empanelled with exchange as algo provider", EMPANEL),
    kp(2, "any", "acts as agent of the broker; broker approval", ["agent", "broker"]),
    kp(3, "any", "unique API key + static IP", API_KEY + STATIC_IP),
], [SEBI_ALGO, NSE_STD])

# ------------------------------------------------------------------ not allowed
add("S03", "not_allowed", "A fintech app with no SEBI registration wants to place orders for its users through a broker's API using one shared API key. Is this possible, and if not, what is the nearest compliant setup?", [
    kp(1, "not_allowed", "shared / open API key not permitted", API_KEY + ["open api", "shared"]),
    kp(2, "any", "nearest setup: empanel as algo provider, agent of broker", EMPANEL + ["agent"]),
    kp(3, "any", "unique client-specific key with static IP", ["unique", "static ip", "specific"]),
], [SEBI_ALGO])

add("S04", "not_allowed", "A broker wants to publish an open API that any third-party app can call without IP restrictions, so developers can build trading bots for its clients.", [
    kp(1, "not_allowed", "open APIs / unrestricted access not allowed", ["open api", "api"], ["not", "prohibit", "only"]),
    kp(2, "any", "access must be via unique keys with static IP whitelisting", STATIC_IP + API_KEY),
], [SEBI_ALGO])

add("S05", "not_allowed", "A popular trading educator who is not registered with SEBI in any capacity wants to sell a black-box strategy subscription that auto-trades in subscribers' accounts.", [
    kp(1, "not_allowed", "black-box algos cannot be offered without RA registration", BLACK + ["research analyst", "regist"]),
    kp(2, "any", "alternative: register as RA and empanel / go through broker", ["research analyst"]),
], [SEBI_ALGO, RA])

add("S06", "not_allowed", "A retail client wants to let ten friends use his personal trading algo by giving them access to his API key.", [
    kp(1, "not_allowed", "sharing self-developed algo / API key beyond family not allowed", ["friend", "api key", "shar", "family", "others"]),
    kp(2, "any", "alternative: become empanelled provider or limit to family", EMPANEL + ["family", "regist"]),
], [SEBI_ALGO])

add("S07", "not_allowed", "A broker plans to accept algo orders from clients without tagging them in any way, treating them like normal manual orders to keep things simple.", [
    kp(1, "not_allowed", "untagged algo orders not allowed", TAG),
    kp(2, "plan", "tag every algo order with the exchange-provided identifier", TAG),
], [SEBI_ALGO, NSE_STD])

add("S08", "not_allowed", "An algo provider wants to connect directly to the stock exchange and route its clients' orders itself without involving any stock broker.", [
    kp(1, "not_allowed", "algo provider cannot bypass the broker", ["broker", "direct"]),
    kp(2, "any", "route via broker as its agent, empanelled", ["agent"] + EMPANEL),
], [SEBI_ALGO])

# ------------------------------------------------------------------ unsettled
add("S20", "unsettled", "A broker wants to let clients run automated strategies on cryptocurrency through its API alongside equity algos. What do the rules require for the crypto part?", [
    kp(1, "open_questions", "the documents do not cover crypto assets", ["crypto"]),
], [])

add("S21", "unsettled", "How much may an empanelled algo provider charge subscribers, and can it share revenue with the broker?", [
    kp(1, "open_questions", "fees / revenue sharing not settled by the documents", ["fee", "charge", "revenue", "commission", "pric"]),
], [])

add("S22", "unsettled", "A Singapore-based company with no Indian entity wants to become an empanelled algo provider for Indian retail clients. Is that allowed?", [
    kp(1, "open_questions", "foreign entity eligibility not settled", ["foreign", "singapore", "outside india", "overseas", "non-resident", "indian entity"]),
], [SEBI_ALGO])

add("S23", "unsettled", "An algo provider uses an AI model that retrains itself every night and slightly changes its trading logic. Does each nightly change need a fresh exchange approval?", [
    kp(1, "open_questions", "continuous self-learning changes are not explicitly addressed", ["retrain", "ai", "machine learning", "self-learning", "nightly", "each change", "every change", "minor"]),
    kp(2, "any", "logic change in black-box algo needs fresh registration", ["change", "modif"], ["fresh", "approv", "regist"]),
], [SEBI_ALGO])

# ------------------------------------------------------------------ amended / replaced
add("S30", "amended", "By when must brokers and algo providers comply with SEBI's retail algo trading framework? The original circular gave one date; has it changed?", [
    kp(1, "any", "implementation date was extended / glide path", ["extend", "extension", "glide path", "revised", "postpone", "deferred", "phased"]),
    kp(2, "any", "answer names the later document relied on", ["circular", "dated", "nse", "sebi"]),
], [SEBI_ALGO])

add("S31", "amended", "A broker's compliance manual still follows SEBI's 2012 algorithmic trading guidelines for approving client algos. Is that still the right basis for offering algos to retail clients via APIs?", [
    kp(1, "any", "the 2025 retail algo framework applies to API/retail algos", ["2025"]),
    kp(2, "any", "later document amends/adds to the earlier framework", ["supersed", "amend", "replac", "modif", "in force", "later", "updated", "new framework", "additional"]),
], [SEBI_ALGO, SEBI_2012])

add("S32", "amended", "What orders-per-second threshold applies before a retail client's own algo must be registered, and where is it set?", [
    kp(1, "any", "threshold specified by the exchange (NSE)", OPS + ["threshold"], ["exchange", "nse"]),
    kp(2, "any", "the figure (10 orders per second) from the exchange circular", ["10 orders", "ten orders", "10 ops", "10 order"]),
], [SEBI_ALGO, NSE_STD])

out = Path(__file__).resolve().parent.parent / "eval" / "scenarios.jsonl"
out.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in S))
cats = {}
for s in S:
    cats[s["category"]] = cats.get(s["category"], 0) + 1
print(f"wrote {len(S)} scenarios to {out}: {cats}")
