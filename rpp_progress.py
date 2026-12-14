"""RPP progress evidence from the published Novus requirements.
All RPP benchmarks are KC and Combat Achievements based.
Final membership approval remains with staff.
"""
RPP_CA = (
    (651, "Dancing Queen", "The Mad Angel"),
    (652, "Smite Fight", "The Mad Angel"),
    (648, "Perfect Mad Angel", "The Mad Angel"),
    (501, "Tentacular", "The Whisperer"),
    (500, "Perfect Whisperer", "The Whisperer"),
    (510, "Serpentine Solo", "The Leviathan"),
    (509, "Perfect Leviathan", "The Leviathan"),
    (102, "Perfect Corrupted Hunllef", "Corrupted Hunllef"),
    (106, "Wolf Puncher II", "Corrupted Hunllef"),
    (606, "Fire Fighter", "Yama"),
    (605, "Shadow Dancer", "Yama"),
)
# Council-confirmed minimum: five Corrupted Gauntlet completions.
RPP_KC = (
    ("Mad Angel", "mad_angel", 25, 25),
    ("Whisperer", "the_whisperer", 10, 10),
    ("Leviathan", "the_leviathan", 20, 20),
    ("Corrupted Gauntlet", "the_corrupted_gauntlet", 5, 5),
    ("Yama", "yama", 10, 10),
    ("CoX", "chambers_of_xeric", 5, 5),
    ("ToB", "theatre_of_blood", 5, 5),
    ("Expert ToA", "tombs_of_amascut_expert", 10, 10),
)
MANUAL_PROOF = ()

# Shared display mapping; do not infer completed new tasks from older totals.
def ca_boss_name(monster):
    name=monster.removeprefix("The ")
    return "Corrupted Gauntlet" if name=="Corrupted Hunllef" else name


def ca_boss_counts():
    counts={}
    for _,_,monster in RPP_CA:
        name=ca_boss_name(monster)
        counts[name]=counts.get(name,0)+1
    return counts

def ca_progress(payload):
    rows = payload.get("data",[]) if isinstance(payload,dict) else []
    if not isinstance(rows,list):
        rows=[]
    result=[]
    for index,name,monster in RPP_CA:
        matches=[r for r in rows if isinstance(r,dict) and r.get("index")==index]
        task=matches[0] if len(matches)==1 else {}
        valid=(str(task.get("name","")).casefold()==name.casefold()
            and str(task.get("monster","")).strip().casefold().removeprefix("the ")==monster.casefold().removeprefix("the "))
        state="unverified"
        if valid and task.get("exempt") is False and type(task.get("completed")) is bool:
            state="complete" if task["completed"] else "incomplete"
        elif valid and task.get("exempt") is True:
            state="exempt_needs_review"
        result.append({"id":index,"name":name,"boss":monster,"status":state})
    return result

def rpp_progress(values, payload):
    values=values or {}
    kc=[]
    for name,key,low,high in RPP_KC:
        value=values.get(key)
        if type(value) is not int or value<0:
            value=None
        status=("unverified" if value is None else
            "below_baseline" if value<low else
            "baseline_range_review" if value<high else "baseline_met")
        kc.append({"name":name,"kc":value,"minimum":low,"upper":high,"status":status})
    ca=ca_progress(payload)
    return {"ca_completed":sum(x["status"]=="complete" for x in ca),
            "ca_total":len(ca),"ca":ca,"kc":kc,
            "manual_proof_required":list(MANUAL_PROOF),
            "staff_approval_required":True}


def rpp_complete(progress):
    ca=progress.get("ca",[])
    kc=progress.get("kc",[])
    return (len(ca)==len(RPP_CA) and len(kc)==len(RPP_KC)
            and all(t["status"]=="complete" for t in ca)
            and all(t["status"]=="baseline_met" for t in kc))
