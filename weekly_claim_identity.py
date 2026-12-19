"""Readable claim topics; database ticket and owner bindings remain authoritative."""

def legacy_claim_topic(competition_id, owner_id):
    return f"NOVUS_WEEKLY_CLAIM:{competition_id}:{owner_id}"


def reward_claim_topic(kind, competition_id):
    if kind not in ("BOTW", "ROTW"):
        raise ValueError("Invalid weekly claim type")
    return f"NOVUS | {kind} Reward Claim | WOM #{competition_id}"


def claim_topic_matches(topic, competition_id, owner_id):
    # The caller must separately verify the persisted channel/owner binding.
    return topic in (legacy_claim_topic(competition_id, owner_id),
                     reward_claim_topic("BOTW", competition_id),
                     reward_claim_topic("ROTW", competition_id))
