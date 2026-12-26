"""Read-only bridge to the single Apex-authored public policy guide."""
import os
from novus_channels import GUILD_ID,COMMUNITY_CATEGORY_ID
from novus_brand_palette import CHAMPAGNE

NAME="ranking-system"
TOPIC="NOVUS | Ranking System • Official Clan Points guide"
TITLES=tuple("NOVUS | "+t for t in ("Ranking System","Rank Progression","Achievements & Cosmetics",
    "Community & Personal Bests","Drop Valuation","Chambers of Xeric","Theatre of Blood","Tombs of Amascut","The Fractured Archive",
    "Nightmare / Phosani","Yama","Desert Treasure II","Fortis Colosseum","Nex","Doom of Mokhaiotl"))
TRIAL_CP_TEXT="Complete your pathway, earn **300 eligible trial CP**, and obtain staff approval. Cosmetics and retroactive achievements do not count toward the trial requirement. Approved CP and tenure carry forward."

def guide_channel(guild):
    if getattr(guild,"id",None)!=GUILD_ID:return None
    matches=[c for c in getattr(guild,"text_channels",()) if c.name==NAME]
    if len(matches)!=1:return None
    c=matches[0]
    return c if c.category_id==COMMUNITY_CATEGORY_ID and c.topic==TOPIC else None

async def read_guide(guild):
    import discord
    channel=guide_channel(guild)
    if channel is None:return None
    raw=os.getenv("NATIVE_DIARY_APEX_BOT_ID","")
    if not raw.isdecimal():raise ValueError("Pinned Apex bot identity required")
    embeds=[]
    async for message in channel.history(limit=20,oldest_first=True):
        if (message.author.id!=int(raw) or not message.author.bot or message.webhook_id
                or message.content or message.components or message.attachments or len(message.embeds)!=1):
            raise ValueError("Unexpected ranking guide message")
        embed=message.embeds[0]
        if (embed.title not in TITLES or embed.colour!=discord.Colour(CHAMPAGNE)
                or not embed.description or len(embed.description)>4096 or embed.fields or embed.url):
            raise ValueError("Unexpected ranking guide embed")
        embeds.append(embed.copy())
    if tuple(e.title for e in embeds)!=TITLES:raise ValueError("Ranking guide incomplete or ambiguous")
    return channel,embeds

def embed_batches(embeds):
    """Respect Discord's 6000-character and 10-embed per message limits."""
    batch=[];size=0
    for embed in embeds:
        amount=len(embed)
        if amount>6000:raise ValueError("Oversize ranking guide")
        if batch and (size+amount>5900 or len(batch)==10):
            yield batch
            batch=[];size=0
        batch.append(embed);size+=amount
    if batch:yield batch

def welcome_rank_line(guild):
    channel=guide_channel(guild)
    if channel is None:return ""
    return f"**Ranking System:** From the January 1 launch, use `/rank` for CP, tenure, rank progression and achievement submissions. Read the complete guide in <#{channel.id}>."
