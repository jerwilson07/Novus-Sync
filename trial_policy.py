"""Canonical Novus trial eligibility and duration policy."""
import calendar
import datetime as dt
from zoneinfo import ZoneInfo

STANDARD_RAID_KC = 200
ALTERNATE_RAID_KC = 100
REQUIRED_VOUCHES = 3
RAID_TRIAL_DAYS = 14
TRIAL_MONTHS = 1
ET = ZoneInfo("America/New_York")
PATHWAY_NAMES = {"kc": "KC Progression", "rpp": "Raid Prep Program", "raidtrial": "Raid Trial"}
RPP_GUIDANCE = "`!rpp` Requirements • `/rpp` My progress"
KC_GUIDANCE = "`!reqs` Membership requirements"
RAID_GUIDANCE = "`!raidtrial` Guide • `/vouch` Member vouches"
STAFF_RAID_GUIDANCE = "`/vouches` Review vouches"
RAIDS = (
    ("CoX", "chambers_of_xeric"),
    ("CoX CM", "chambers_of_xeric_challenge_mode"),
    ("ToB", "theatre_of_blood"),
    ("ToB HM", "theatre_of_blood_hard_mode"),
    ("ToA Expert", "tombs_of_amascut_expert"),
    ("TFA", "the_fractured_archive"),
)
EXTRAS = (("Inferno", "tzkal_zuk"), ("Colosseum", "sol_heredit"))

def kc_qualification(values):
    total=sum(v for _,key in RAIDS if type(v:=values.get(key)) is int and v>=0)
    special=any(type(v:=values.get(key)) is int and v>=1 for _,key in EXTRAS)
    return total,(f"{STANDARD_RAID_KC}+ total raid KC" if total>=STANDARD_RAID_KC else
                  f"{ALTERNATE_RAID_KC}+ raid KC + Inferno/Colosseum" if total>=ALTERNATE_RAID_KC and special else None)

def trial_deadline(started,pathway):
    if started is None or pathway not in PATHWAY_NAMES:
        return None
    local=started.astimezone(ET)
    if pathway=="raidtrial":
        return local+dt.timedelta(days=RAID_TRIAL_DAYS)
    year,month=divmod(local.year*12+local.month-1+TRIAL_MONTHS,12)
    month+=1
    return local.replace(year=year,month=month,day=min(local.day,calendar.monthrange(year,month)[1]))

TRIAL_REQUIREMENTS = {
    "kc": f"Meet direct-entry KC requirements within {TRIAL_MONTHS} month.\n{KC_GUIDANCE}",
    "rpp": f"Complete RPP within {TRIAL_MONTHS} month, including proof.\n{RPP_GUIDANCE} • {KC_GUIDANCE}",
    "raidtrial": f"Obtain {REQUIRED_VOUCHES} unique member vouches within {RAID_TRIAL_DAYS//7} weeks.\n{RAID_GUIDANCE}",
}
