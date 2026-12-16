"""Prospective recruitment claims from the existing application workflow.

A named referrer is not verified recruitment. Store only explicit Discord
identities after a successful new full-member approval. No CP is awarded.
"""
import hashlib
import json
import re
from datetime import datetime,timezone
from novus_roles import GUILD_ID,ROLE_IDS

def positive(value):
    return type(value) is int and 0<value<=2**63-1

def explicit_referrer(value):
    if not isinstance(value,str):
        return None
    value=value.replace("\u200b","").replace("\u2800","").strip()
    match=re.fullmatch(r"(?:<@!?(\d{15,19})>|(\d{15,19}))",value)
    if not match:
        return None
    did=int(match[1] or match[2])
    return did if positive(did) else None

def eligible_recruiter(member):
    if member is None or member.bot:
        return False
    roles={r.id for r in member.roles}
    return ({ROLE_IDS["member"],ROLE_IDS["verified"]}<=roles
            and not roles & {ROLE_IDS["trial member"],ROLE_IDS["clan friend"]})

def record_candidate(conn,*,applicant_id,recruiter_id,channel_id,report_id,response_id,
                     reviewer_id,approved_at,applicant_wom_id,recruiter_wom_id):
    ids=(applicant_id,recruiter_id,channel_id,report_id,response_id,reviewer_id,applicant_wom_id,recruiter_wom_id)
    if any(not positive(v) for v in ids) or applicant_id==recruiter_id or applicant_id==reviewer_id or applicant_wom_id==recruiter_wom_id:
        raise ValueError("Distinct verified recruitment identities required")
    at=datetime.fromisoformat(approved_at)
    if at.tzinfo is None or at>datetime.now(timezone.utc):
        raise ValueError("Valid approval timestamp required")
    # The final approval must already be durable and match this application.
    approved=conn.execute("SELECT reviewer_id, approved_at FROM application_final_approvals WHERE channel_id=? AND message_id=?",(channel_id,report_id)).fetchone()
    if approved is None or tuple(approved)!=(reviewer_id,approved_at):
        raise ValueError("Final application approval not verified")
    submitted=conn.execute("SELECT applicant_id,response_id FROM application_form_submissions WHERE channel_id=? AND report_id=?",(channel_id,report_id)).fetchone()
    if submitted is None or tuple(submitted)!=(applicant_id,response_id):
        raise ValueError("Application evidence changed")
    record={"guild_id":GUILD_ID,"applicant_id":applicant_id,"recruiter_id":recruiter_id,
            "channel_id":channel_id,"report_id":report_id,"response_id":response_id,
            "reviewer_id":reviewer_id,"approved_at":approved_at,"applicant_wom_id":applicant_wom_id,
            "recruiter_wom_id":recruiter_wom_id,"status":"unverified_referral_claim"}
    raw=json.dumps(record,sort_keys=True,separators=(",",":"),allow_nan=False)
    digest=hashlib.sha256(raw.encode()).hexdigest()
    conn.execute("""CREATE TABLE IF NOT EXISTS cp_recruitment_candidates(
        applicant_id INTEGER NOT NULL,digest TEXT NOT NULL,record_json TEXT NOT NULL,
        PRIMARY KEY(applicant_id,digest))""")
    old=conn.execute("SELECT record_json FROM cp_recruitment_candidates WHERE applicant_id=? AND digest=?",(applicant_id,digest)).fetchone()
    if old:
        if old[0]!=raw:
            raise ValueError("Recruitment candidate integrity mismatch")
        return "unchanged"
    prior=conn.execute("SELECT COUNT(*) FROM cp_recruitment_candidates WHERE applicant_id=?",(applicant_id,)).fetchone()[0]
    conn.execute("INSERT INTO cp_recruitment_candidates VALUES (?,?,?)",(applicant_id,digest,raw))
    return "conflict" if prior else "recorded"
