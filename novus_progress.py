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
GOLD_NAMES={f"nvg_{color}{pos}" for color in ("g","c","e","1","2","3") for pos in POSITIONS}
KC_PATTERN=re.compile(r"(?m)^(?:(?:🟩|⬛|🟨|▰|▱)|<a?:[A-Za-z0-9_]+:\d+>)+\s+\*\*([\d,]+)/(\d+) (?:raid )?KC\*\*(?: • \d+ remaining)?")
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

def gold_segment_png(color,pos):
    """Thin rounded gold bar, with quarter-tile fill for partial progress."""
    from PIL import Image, ImageDraw
    size=128
    top,bottom=43,85
    mask=Image.new("L",(size,size))
    left=0 if pos=="l" else -24
    right=127 if pos=="r" else 151
    ImageDraw.Draw(mask).rounded_rectangle((left,top,right,bottom),radius=21,fill=255)
    pixels=Image.new("RGBA",(size,size))
    draw=ImageDraw.Draw(pixels)
    portion=int(color)/4 if color in ("1","2","3") else 1
    for y in range(top,bottom+1):
        t=(y-top)/(bottom-top)
        for x in range(size):
            palette=PALETTES[("g" if x<size*portion else "e") if color in ("1","2","3") else color]
            a,b,f=(palette[0],palette[1],t*2) if t<.5 else (palette[1],palette[2],(t-.5)*2)
            draw.point((x,y),fill=tuple(round(a[i]+(b[i]-a[i])*f) for i in range(3))+(255,))
    pixels.putalpha(mask)
    out=io.BytesIO()
    pixels.save(out,format="PNG",optimize=True)
    return out.getvalue()

async def load_progress_emojis(bot):
    """Reuse names after a restart. Never modify or delete other emoji assets."""
    try:
        existing={e.name:e for e in await bot.fetch_application_emojis()}
        for name in sorted(NAMES | GOLD_NAMES):
            if name not in existing:
                color,pos=name[-2:]
                existing[name]=await bot.create_application_emoji(name=name,image=gold_segment_png(color,pos) if name.startswith("nvg_") else segment_png(color,pos))
        result={name:str(existing[name]) for name in NAMES | GOLD_NAMES}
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


def style_trial_kc(content,emojis,limit=2000):
    """Prefer five gold tiles; shorten the bar rather than reverting to blocks."""
    if not GOLD_NAMES.issubset(emojis):
        return content

    def render(slots):
        def replace(match):
            n=int(match.group(1).replace(",",""))
            d=int(match.group(2))
            if d<=0:
                return match.group(0)
            units=min(slots*4,max(1 if n>0 else 0,n*slots*4//d))
            parts=[]
            for i in range(slots):
                pos="l" if i==0 else "r" if i==slots-1 else "m"
                fill=max(0,min(4,units-i*4))
                color=("c" if n>=d else "g") if fill==4 else str(fill) if fill else "e"
                parts.append(emojis[f"nvg_{color}{pos}"])
            return "".join(parts)+f" **{n:,}/{d} KC**"
        return KC_PATTERN.sub(replace,content)

    # Keep all member rows and the numerical KC counts. Discord counts each
    # custom emoji's full markup toward the 2,000-character message limit.
    for slots in (5,4,3,2):
        styled=render(slots)
        if len(styled)<=limit:
            if slots<5 and styled!=content:
                logger.info("Novus gold KC bars compacted tiles=%s characters=%s",slots,len(styled))
            return styled
    logger.warning("Novus gold KC bars exceed inline budget characters=%s",len(content))
    return content
