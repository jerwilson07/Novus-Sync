"""Reusable Novus progress-bar style; provision only bot-owned application emojis."""
import io
import logging
import re

logger=logging.getLogger("WOMBot")
PALETTES={
    "g":((247,218,151),(193,145,65),(138,96,34)),
    "c":((100,250,169),(37,207,120),(18,146,84)),
    "e":((68,73,84),(48,52,61),(38,41,48)),
}
POSITIONS=("l","m","r")
NAMES={f"nvp_{color}{pos}" for color in PALETTES for pos in POSITIONS}
BAR_PATTERN=re.compile(r"(?m)^(🟩*⬛+|🟩+)(?= \*\*)")

def segment_png(color,pos):
    """128px transparent PNG; identical edges on interior tiles."""
    from PIL import Image, ImageDraw
    size=128
    top,bottom=37,91
    mask=Image.new("L",(size,size))
    draw=ImageDraw.Draw(mask)
    left=2 if pos=="l" else -30
    right=125 if pos=="r" else 158
    draw.rounded_rectangle((left,top,right,bottom),radius=24,fill=255)
    pixels=Image.new("RGBA",(size,size))
    line=ImageDraw.Draw(pixels)
    high,mid,low=PALETTES[color]
    for y in range(top,bottom+1):
        t=(y-top)/(bottom-top)
        a,b,f=(high,mid,t*2) if t<.5 else (mid,low,(t-.5)*2)
        rgb=tuple(round(a[i]+(b[i]-a[i])*f) for i in range(3))
        line.line((0,y,size-1,y),fill=(*rgb,255))
    pixels.putalpha(mask)
    out=io.BytesIO()
    pixels.save(out,format="PNG",optimize=True)
    return out.getvalue()

async def load_progress_emojis(bot):
    """Reuse names after a restart. Never modify or delete other emoji assets."""
    try:
        existing={e.name:e for e in await bot.fetch_application_emojis()}
        for name in sorted(NAMES):
            if name not in existing:
                color,pos=name[-2:]
                existing[name]=await bot.create_application_emoji(name=name,image=segment_png(color,pos))
        result={name:str(existing[name]) for name in NAMES}
        logger.info("Novus progress emojis ready count=%s",len(result))
        return result
    except Exception:
        logger.exception("Novus progress emojis unavailable; using Unicode fallback")
        return {}

def style_progress(content,emojis,limit=2000):
    """Only replace leading progress bars; preserve exact counts and message budget."""
    if not NAMES.issubset(emojis):
        return content
    def replace(match):
        raw=match.group()
        filled=raw.count("🟩")
        count=len(raw)
        if count<2:
            return raw
        result=[]
        for i in range(count):
            pos="l" if i==0 else "r" if i==count-1 else "m"
            color=("c" if filled==count else "g") if i<filled else "e"
            result.append(emojis[f"nvp_{color}{pos}"])
        return "".join(result)
    styled=BAR_PATTERN.sub(replace,content)
    # Discord custom emoji markup is longer than Unicode. Never force a
    # previously inline report into an attachment merely for decoration.
    return styled if len(styled)<=limit else content
