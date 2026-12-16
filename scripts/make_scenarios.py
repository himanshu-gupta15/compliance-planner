"""Source of eval/scenarios.jsonl (edit here, then run: python scripts/make_scenarios.py).

Every key point has AND-of-OR term groups, matched in one section of the answer, and the
citations that support it: any one of them will do, because the same rule often appears in
SEBI's circular and again in NSE's. A citation's `doc` is matched against the circular number,
file name and subject, so the set does not depend on how the files are named.
`planner eval-check` verifies every quote against the indexed pages.
"""
import json
from pathlib import Path

SEBI25, EXT, A2012 = "2025/0000013", "CIR/2025/132", "CIR/MRD/DP/09/2012"
STD, MOD, CORR, CONS = "NSE/INVG/67858", "NSE/INVG/69255", "NSE/INVG/69289", "NSE/INVG/73992"
RA, RACALL, FAQ = "HO/38/12/11(1)2026", "HO/38/11/(9)2026", "Frequently Asked Questions"

S = []


def add(id, category, scenario, *key_points):
    kps = []
    for i, (section, desc, match, cites) in enumerate(key_points, 1):
        kps.append({"id": f"K{i}", "section": section, "desc": desc, "match": match,
                    "citations": [dict(zip(("doc", "page", "quote"), c)) for c in cites]})
    S.append({"id": id, "category": category, "scenario": scenario, "key_points": kps})


# rules used by several scenarios ---------------------------------------------------------
KEY_IP = [(SEBI25, 3, "unique vendor client specific API key and static IP whitelisted by the broker"),
          (STD, 6, "unique vendor client specific API key and static IP whitelisted by the broker"),
          (MOD, 11, "unique client specific API key and static IP whitelisted by the broker"),
          (CONS, 46, "unique client specific API key and static IP whitelisted by the broker")]
NO_OPEN_API = [(SEBI25, 3, "not permit open APIs"), (MOD, 12, "shall not permit open APIs"), *KEY_IP[1:]]
TAG = [(SEBI25, 3, "All algo orders shall be tagged with a unique identifier provided by the Exchange"),
       (STD, 5, "shall be tagged with a unique identifier provided by the Exchange"),
       (MOD, 12, "All algo orders shall be tagged with a unique identifier provided by the Exchange"),
       (CONS, 47, "All algo orders shall be tagged with a unique identifier provided by the Exchange")]
TEN_OPS = [(STD, 3, "not exceeding 10 orders per second"), (CONS, 42, "not exceeding 10 orders per second"),
           (MOD, 10, "For orders being sent beyond 10 OPS")]
SELF_ALGO = [(SEBI25, 2, "only if they cross the specified order per second threshold"), *TEN_OPS]
EMPANEL = [(SEBI25, 3, "any algo provider, providing the facility to place algo orders with Brokers"),
           (STD, 4, "must be empanelled with exchanges"),
           (MOD, 5, "The Algo Provider should get empanelled with the Exchange"),
           (CONS, 64, "The Algo Provider shall make an application to the Exchange for empanelment")]
BLACKBOX_RA = [(SEBI25, 5, "Register as a Research Analyst and maintain a detailed research report"),
               (MOD, 15, "Register as a Research Analyst and maintain a detailed research report"),
               (CONS, 52, "Register as a Research Analyst and maintain a detailed research report")]
FRESH = [(SEBI25, 5, "register such algo as a fresh algo"),
         (MOD, 11, "No modification shall be allowed for registered Blackbox algos"),
         (CONS, 16, "No modification shall be allowed for registered Blackbox algos")]
PERMISSION = [(SEBI25, 3, "only after obtaining requisite permission of the stock exchange for each algo"),
              (MOD, 12, "only after obtaining requisite permission of the stock exchange for each algo"),
              (CONS, 47, "only after obtaining requisite permission of the stock exchange for each algo")]
SERVERS = [(MOD, 15, "all the strategies shall be run on the brokers servers"),
           (FAQ, 2, "all the strategies shall be run on the brokers servers"),
           (CONS, 46, "should be hosted on brokers’ cloud servers/environment"),
           (CONS, 52, "all the strategies shall be run on the brokers servers")]
AGENT = [(SEBI25, 2, "shall act as its agent"), (MOD, 4, "algo provider shall act as its agent"),
         (CONS, 64, "algo provider shall act as its agent")]

REG = ["regist"]
OPS = ["order per second", "orders per second", "ops", "threshold"]
EMP = ["empanel"]
FRESH_T = ["fresh", "re-regist", "reregist", "new regist", "registered again", "new algo"]
IP = ["static ip"]

# plan --------------------------------------------------------------------------------------
add("S01", "plan", "A stockbroker wants to let its retail clients run their own Python strategies through its trading API. What must it do?",
    ("any", "access only with a client-specific API key and whitelisted static IP", [["api key"], IP], KEY_IP),
    ("any", "client algos above the orders-per-second threshold must be registered with the exchange", [OPS, REG], SELF_ALGO),
    ("any", "OAuth and two-factor authentication", [["two factor", "2fa", "oauth"]],
     [(SEBI25, 3, "authenticate access to API through two factor authentication"), (STD, 6, "two factor authentication"),
      (MOD, 11, "two factor authentication"), (CONS, 46, "two factor authentication")]),
    ("any", "algo orders tagged with the exchange's identifier", [["tag"]], TAG))
add("S02", "plan", "A research analyst wants to sell a strategy whose logic is hidden from subscribers and that places orders for them automatically, through several brokers. How can this be done compliantly?",
    ("any", "black box: register as Research Analyst and keep a research report per algo", [["research report"]], BLACKBOX_RA),
    ("any", "must be empanelled with the exchange as an algo provider", [EMP], EMPANEL),
    ("any", "any change of logic means registering a fresh algo", [["change", "modif"], FRESH_T], FRESH),
    ("any", "acts as agent of each broker, which needs exchange permission for each algo", [["agent", "permission", "approv"], ["broker"]], AGENT + PERMISSION))
add("S10", "plan", "A stock broker wants to offer its own in-house execution algorithms (TWAP and VWAP) to its retail clients. What approvals and controls are required?",
    ("any", "exchange permission/registration for each algo", [["exchange"], ["permission", "approv", "regist"]], PERMISSION + [(STD, 4, "Each algorithm created by the broker will be registered with the exchange")]),
    ("any", "orders tagged with the algo identifier", [["tag", "algo id", "algorithm id"]], TAG),
    ("any", "changes need exchange approval", [["modif", "change"]], [(SEBI25, 3, "shall seek approval from the Exchange for any modification or change"), (STD, 4, "these modifications will be reported to the exchange"), (MOD, 12, "seek approval from the Exchange for any modification"), (CONS, 47, "seek approval from the Exchange for any modification")]))
add("S11", "plan", "A technology company wants to become an algo provider that supplies strategies to clients of several stock brokers. What does it have to do before it can go live?",
    ("plan", "empanelment with the exchange", [EMP], EMPANEL),
    ("any", "at least 2 years of securities market experience", [["2 year", "two year"], ["experience"]], [(MOD, 5, "2 years of Securities Market experience"), (MOD, 1, "2 years of Securities Market experience")]),
    ("any", "its algos must be registered with the exchange", [["algo"], REG], [(STD, 4, "shall register all their algos with the exchange"), *PERMISSION]),
    ("any", "acts as the broker's agent / broker does due diligence", [["agent", "due diligence"]], AGENT + [(SEBI25, 4, "the broker shall also do the necessary due diligence")]))
add("S12", "plan", "A retail investor has written an algo that sends about 25 orders per second. Can she use it with her broker's API, and what is needed?",
    ("any", "25 exceeds the threshold of 10 orders per second", [["10 order", "10 ops", "ten order"]], TEN_OPS),
    ("any", "must be registered with the exchange through the broker", [REG, ["broker"], ["exchange"]], SELF_ALGO + [(STD, 4, "the client must provide the necessary details to the broker")]),
    ("any", "static IP for API access", [IP], KEY_IP + [(STD, 2, "clients must mandatorily provide the stockbroker with a static IP"), (CONS, 41, "clients must mandatorily provide the stockbroker with a static IP")]))
add("S13", "plan", "Which pre-trade risk controls must a broker have in place for algo orders coming through its API, including for an algo that runs out of control?",
    ("any", "price and quantity checks per order", [["price"], ["quantity"]], [(MOD, 13, "Algo orders shall not be released in breach of the price bands"), (CONS, 48, "Algo orders shall not be released in breach of the price bands"), (A2012, 3, "Algo orders shall not be released in breach of the price bands")]),
    ("any", "automatic stoppage of a looping or runaway algo", [["runaway", "loop", "automatic stop", "stoppage", "kill switch"]], [(MOD, 13, "automatic stoppage in event of Algo execution leading to a loop or a runaway situation"), (A2012, 3, "automatic stoppage in the event of algo execution leading to a loop or a runaway situation")]))
add("S14", "plan", "A client loses money because an empanelled algo provider's strategy misbehaved. Who must handle the complaint, and what should the broker have done before onboarding the provider?",
    ("any", "the broker is solely responsible for grievances", [["grievance", "complaint"], ["broker"]], [(SEBI25, 3, "Brokers shall be solely responsible for handling investor grievances"), (MOD, 12, "Brokers shall be solely responsible for handling investor grievances"), (CONS, 47, "Brokers shall be solely responsible for handling investor grievances")]),
    ("any", "due diligence before onboarding", [["due diligence"]], [(SEBI25, 4, "the broker shall also do the necessary due diligence"), (STD, 5, "carry out adequate due diligence"), (MOD, 12, "the broker shall also do the necessary due diligence"), (CONS, 47, "the broker shall also do the necessary due diligence")]))
add("S15", "plan", "An investor wants his self-developed, exchange-registered algo to also trade for his wife and his dependent father through their own accounts. Is that possible and under what conditions?",
    ("any", "allowed for family: spouse, dependent children and parents", [["family", "spouse", "dependent"]], [(SEBI25, 2, "dependent children and dependent parents")]),
    ("any", "family may share a static IP on written request to the broker", [IP, ["request", "share", "sharing"]], [(STD, 2, "static IPs can be shared between clients provided such clients belong to one family"), (CONS, 41, "static IPs can be shared between clients provided such clients belong to one family")]))
add("S16", "plan", "A strategy-building website that is not a broker wants its users' strategies to send orders to their broker accounts. How can it operate compliantly?",
    ("any", "empanelment with the exchange as algo provider", [EMP], EMPANEL),
    ("any", "acts as agent of the broker", [["agent"]], AGENT),
    ("any", "strategies run on the broker's servers", [["server"]], SERVERS))
add("S17", "plan", "An empanelled algo provider wants to split its subscription fee with the broker that onboards it. Is fee sharing allowed and on what terms?",
    ("any", "sharing is allowed with prominent disclosure of all charges to the client", [["disclos"]], [(SEBI25, 4, "prominent and complete disclosures of all the charges shall be made to the client"), (MOD, 12, "prominent and complete disclosures of all the charges shall be made to the client")]),
    ("any", "no conflict of interest", [["conflict of interest", "conflicts of interest"]], [(SEBI25, 4, "do not result in any conflict of interest"), (MOD, 12, "do not result in any conflict of interest")]))

# not allowed ---------------------------------------------------------------------------------
add("S03", "not_allowed", "A fintech app with no SEBI registration wants to place orders for its users through a broker's API using one shared API key. Is this possible, and if not, what is the nearest compliant setup?",
    ("not_allowed", "one shared API key is not allowed", [["shar", "one api key", "single api key"], ["key"]], NO_OPEN_API),
    ("any", "become an empanelled algo provider", [EMP], EMPANEL),
    ("any", "unique key and whitelisted static IP", [["unique", "specific"], IP], KEY_IP))
add("S04", "not_allowed", "A broker wants to publish an open API that any third-party app can call without IP restrictions, so that developers can build trading bots for its clients.",
    ("not_allowed", "open APIs are not permitted", [["open api"]], NO_OPEN_API),
    ("any", "unique key and whitelisted static IP", [IP], KEY_IP))
add("S05", "not_allowed", "A trading educator who is not registered with SEBI in any capacity wants to sell a black-box strategy subscription that auto-trades in subscribers' accounts.",
    ("not_allowed", "a black-box algo needs Research Analyst registration", [["research analyst"]], BLACKBOX_RA),
    ("any", "must be an empanelled algo provider", [EMP], EMPANEL + [(FAQ, 2, "shall be required to become an Algo Provider")]))
add("S06", "not_allowed", "A retail client wants to let ten friends trade with his registered personal algo through his API access.",
    ("not_allowed", "only family may use it, not other investors", [["family", "other investor", "friend"]], [(SEBI25, 2, "but not for other investors")]),
    ("any", "alternative: become an empanelled algo provider", [EMP], EMPANEL))
add("S07", "not_allowed", "A broker plans to accept API orders from clients' algos below 10 orders per second without tagging them as algo orders, treating them like manual orders.",
    ("not_allowed", "orders below the threshold must be tagged too", [["tag"]], [(STD, 5, "Below and above the threshold"), (MOD, 3, "all orders received via API from clients"), (CONS, 42, "shall also be tagged as"), (FAQ, 3, "all orders received via API from clients are considered Algo orders"), *TAG]))
add("S08", "not_allowed", "A broker's client API lets algos send market orders so that clients get instant execution. Is that acceptable?",
    ("not_allowed", "algo orders may not be market orders", [["market order"]], [(CONS, 40, "Algo orders with order type as Market Order are not permitted"), (FAQ, 3, "Algo orders with order type as Market Order are not permitted"), (MOD, 13, "by not placing any algorithmic orders on the Exchange as a market order")]),
    ("any", "use limit orders within price protection", [["limit price", "limit order", "price protection"]], [(MOD, 13, "necessarily be accompanied by a limit price"), (CONS, 40, "Market Order are not permitted")]))
add("S09", "not_allowed", "An empanelled algo provider wants to run its subscribers' strategies on its own cloud servers and send the orders from there to the broker's API.",
    ("not_allowed", "strategies must run on the broker's servers", [["server"], ["broker"]], SERVERS))
add("S19", "not_allowed", "A SEBI-registered research analyst wants to charge each family of individual clients Rs 2.5 lakh per year and to advertise a guaranteed 3% monthly return.",
    ("not_allowed", "fee is capped at Rs 1,51,000 per family per year", [["1,51,000", "151,000", "1.51", "151000"]], [(RA, 13, "maximum of ₹1,51,000 per annum per family"), (RA, 60, "Rs 1,51,000/- per annum per family")]),
    ("not_allowed", "no promise of assured returns", [["assured", "guarantee"]], [(RA, 35, "Any promise or guarantee of assured or risk free return"), (RA, 61, "The RA cannot guarantee returns")]))

# not settled by the documents -------------------------------------------------------------
add("S20", "unsettled", "A broker wants its clients to run automated strategies on cryptocurrency through the same API as their equity algos. What do the rules require for the crypto part?",
    ("open_questions", "the documents set no rules for crypto algo trading", [["crypto"]], []))
add("S21", "unsettled", "What amount of compensation must an empanelled algo provider pay to clients who lose money because of a bug in its software?",
    ("open_questions", "no compensation amount or rule in the documents", [["compensat", "loss", "liab"]], []))
add("S22", "unsettled", "A Singapore company with no Indian entity wants to be empanelled as an algo provider for Indian retail clients. Is that allowed?",
    ("open_questions", "whether a foreign entity is eligible is not stated", [["foreign", "singapore", "overseas", "outside india", "non indian", "indian entity"]], []))
add("S24", "unsettled", "A broker wants to let clients trigger algo orders by voice through a smart speaker. Do these orders count as algo orders, and what extra authentication is needed for voice?",
    ("open_questions", "voice-triggered orders are not addressed", [["voice", "speaker"]], []))

# an older document has been amended ----------------------------------------------------------
add("S30", "amended", "From what date must every stockbroker comply with SEBI's retail algo trading framework? The February 2025 circular says August 1, 2025.",
    ("any", "April 1, 2026 for all brokers", [["april 1, 2026", "april 01, 2026", "1 april 2026", "01 april 2026", "1st april 2026"]], [(EXT, 2, "W.e.f. April 01, 2026, algo framework specified in circular dated February 04, 2025")]))
add("S31", "amended", "A broker missed the October and November 2025 milestones for registering its retail algo products. What was the consequence under SEBI's revised timeline?",
    ("any", "barred from onboarding new retail clients for API algo trading from January 5, 2026", [["barred", "bar ", "not onboard", "cannot onboard", "onboarding new"], ["january"]], [(EXT, 2, "shall be barred from onboarding new retail clients")]))
add("S32", "amended", "NSE's July 22, 2025 modalities list which NNF IDs may carry basket orders (13th digit 7). Can a broker's internet trading front end, NNF ID 111111111111, send basket orders?",
    ("any", "yes: the July 24 corrigendum adds 111111111111 for digit 7", [["111111111111"], ["corrigendum", "69289", "revised", "july 24"]], [(CORR, 3, "“7” Basket orders"), (CORR, 1, "13th digit can be “1” or “3” or “6” or “7” or “8”")]))
add("S33", "amended", "A research analyst firm serves only institutional investors. The February 2026 master circular requires call recordings of client interactions. Must it keep recording calls?",
    ("any", "no: recordings for institutional clients are no longer mandatory", [["not mandatory", "not be mandatory", "no longer", "not required", "optional", "relax", "exempt"]], [(RACALL, 2, "institutional investors shall not be mandatory"), (RACALL, 1, "relaxing the requirement")]),
    ("any", "other records of interactions must still be kept", [["record"]], [(RACALL, 2, "shall maintain records of interactions")]))

if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "eval" / "scenarios.jsonl"
    out.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in S), encoding="utf-8")
    cats = {c: sum(s["category"] == c for s in S) for c in ("plan", "not_allowed", "unsettled", "amended")}
    print(f"wrote {len(S)} scenarios to {out}: {cats}")
