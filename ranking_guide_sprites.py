"""OSRS Wiki inventory sprites for the Novus achievement catalogue.

Use the original PNGs (Jagex item artwork, sourced from OSRS Wiki), not
generated lookalikes. Application emojis don't consume server emoji slots.
Only these explicitly named assets may be created; never replace/delete.
"""
import asyncio
import io
from urllib.parse import quote

import aiohttp
from novus_emojis import EMOJIS
import re

# Canonical award keys, namespaced application emoji, OSRS Wiki image filename.
WIKI_SPRITES={
    "fang ornament kit":("novus_guide_fang","Cursed_phalanx.png"),
    "blorva":("novus_guide_blorva","Ancient_blood_ornament_kit.png"),
    "radiant oathplate":("novus_guide_radiant","Purifying_sigil.png"),
    "masori crafting kit":("novus_guide_masori","Masori_crafting_kit.png"),
    "menaphite ornament kit":("novus_guide_menaphite","Menaphite_ornament_kit.png"),
    "ancient remnant":("novus_guide_ancient_remnant","Ancient_remnant.png"),
    "remnant of akkha":("novus_guide_akkha","Remnant_of_Akkha.png"),
    "remnant of ba-ba":("novus_guide_baba","Remnant_of_Ba-Ba.png"),
    "remnant of kephri":("novus_guide_kephri","Remnant_of_Kephri.png"),
    "remnant of zebak":("novus_guide_zebak","Remnant_of_Zebak.png"),
    "jalrek-jad":("novus_guide_jalrek","JalRek-Jad.png"),
    "ancient fabric":("novus_guide_fabric","Ancient_fabric.png"),
}
WIKI_SPRITES.update({key:("novus_guide_"+re.sub(r"[^a-z0-9]+","_",key).strip("_")[:20],filename) for key,filename in {"pvm pet":"Pet_snakeling.png","skilling pet":"Rock_golem.png","twisted ancestral kit":"Twisted_ancestral_colour_kit.png","metamorphic dust":"Metamorphic_dust.png","sanguine ornament kit":"Sanguine_ornament_kit.png","holy ornament kit":"Holy_ornament_kit.png","sanguine dust":"Sanguine_dust.png","prayer scrolls":"Dexterous_prayer_scroll.png","twisted buckler":"Twisted_buckler.png","dragon hunter crossbow":"Dragon_hunter_crossbow.png","ancestral pieces":"Ancestral_robe_top.png","dinh's bulwark":"Dinh's_bulwark.png","dragon claws":"Dragon_claws.png","elder maul":"Elder_maul.png","kodai insignia":"Kodai_insignia.png","avernic defender hilt":"Avernic_defender_hilt.png","justiciar pieces":"Justiciar_chestguard.png","sanguinesti staff":"Sanguinesti_staff.png","ghrazi rapier":"Ghrazi_rapier.png","lightbearer":"Lightbearer.png","osmumten's fang":"Osmumten's_fang.png","elidinis' ward":"Elidinis'_ward.png","masori pieces":"Masori_body.png","rondache":"Rondache.png","zorya's tome":"Zorya's_tome.png","horn of bran":"Horn_of_Bran.png","ascension crossbows":"Ascension_crossbows.png","nightmare staff":"Nightmare_staff.png","inquisitor's great helm":"Inquisitor's_great_helm.png","inquisitor's hauberk":"Inquisitor's_hauberk.png","inquisitor's plateskirt":"Inquisitor's_plateskirt.png","inquisitor's mace":"Inquisitor's_mace.png","orbs":"Harmonised_orb.png","soulflame horn":"Soulflame_horn.png","oathplate pieces":"Oathplate_chest.png","virtus mask":"Virtus_mask.png","virtus robe top":"Virtus_robe_top.png","virtus robe bottom":"Virtus_robe_bottom.png","vestiges":"Ultor_vestige.png","soulreaper axe components":"Executioner's_axe_head.png","sunfire fanatic pieces":"Sunfire_fanatic_cuirass.png","tonalztics of ralos":"Tonalztics_of_ralos.png","ancient hilt":"Ancient_hilt.png","zaryte vambraces":"Zaryte_vambraces.png","torva pieces":"Torva_platebody.png","nihil horn":"Nihil_horn.png","mokhaiotl cloth":"Mokhaiotl_cloth.png","eye of ayak":"Eye_of_ayak.png","avernic treads":"Avernic_treads.png","twisted bow":"Twisted_bow.png","scythe of vitur":"Scythe_of_vitur.png","tumeken's shadow":"Tumeken's_shadow.png","obligator":"Obligator.png","dt2":"The_Leviathan.png","colosseum":"Sol_Heredit.png","doom":"Doom_of_Mokhaiotl.png"}.items()})
EXISTING={"master ca":"master","grandmaster ca":"grandmaster",
          "infernal cape":"infernal","dizana's quiver":"quiver"}
SPRITES={}
MAX_BYTES=128*1024

def achievement_icon(key):
    return EMOJIS.get(EXISTING[key],"") if key in EXISTING else SPRITES.get(key,"")

def with_achievement_icon(key,label):
    icon=achievement_icon(key)
    return f"{icon} {label}" if icon else label

def bind_application_sprites(emojis):
    SPRITES.clear()
    for key,(name,_) in WIKI_SPRITES.items():
        matches=[e for e in emojis if e.name==name and getattr(e,"available",True) and not e.animated]
        if len(matches)==1:
            e=matches[0]
            SPRITES[key]=f"<:{e.name}:{e.id}>"
    return tuple(key for key in WIKI_SPRITES if key not in SPRITES)

def validate_sprite(data):
    from PIL import Image
    if not isinstance(data,bytes) or not 0<len(data)<=MAX_BYTES:
        raise ValueError("Unsupported sprite size")
    with Image.open(io.BytesIO(data)) as img:
        if (img.format!="PNG" or not 1<=img.width<=512 or not 1<=img.height<=512
                or getattr(img,"is_animated",False)):
            raise ValueError("Expected static Wiki PNG")
        img.verify()
    return data

async def download_sprite(session,filename):
    # Exact Wiki image names only. The historic capitalization for JalRek-Jad
    # is a fallback for the same item, never the base Jad pet.
    names=[filename]
    if filename=="JalRek-Jad.png":
        names.append("Jalrek-jad.png")
    for name in names:
        url="https://oldschool.runescape.wiki/images/"+quote(name,safe="")
        async with session.get(url,allow_redirects=False) as response:
            if response.status!=200 or response.content_type!="image/png":
                continue
            data=bytearray()
            async for chunk in response.content.iter_chunked(8192):
                data.extend(chunk)
                if len(data)>MAX_BYTES:
                    raise ValueError("Wiki sprite too large")
            return validate_sprite(bytes(data))
    raise ValueError("Wiki image unavailable")

async def provision_achievement_sprites(bot,*,loader=download_sprite):
    emojis=list(await bot.fetch_application_emojis())
    bind_application_sprites(emojis)
    results={}
    timeout=aiohttp.ClientTimeout(total=6)
    async with aiohttp.ClientSession(timeout=timeout,headers={"User-Agent":"Novus-Sync/1.0 (OSRS clan Discord reference icons)"}) as session:
        pending=[]
        for key,(name,filename) in WIKI_SPRITES.items():
            matches=[e for e in emojis if e.name==name]
            if matches:
                results[key]="existing" if key in SPRITES else "name conflict"
            else:
                pending.append((key,name,filename))
        slots=asyncio.Semaphore(8)
        async def fetch(entry):
            key,name,filename=entry
            async with slots:
                try:return key,name,await loader(session,filename)
                except Exception as exc:return key,name,exc
        for key,name,data in await asyncio.gather(*(fetch(entry) for entry in pending)):
            if isinstance(data,Exception):
                results[key]=type(data).__name__
                continue
            try:
                emoji=await bot.create_application_emoji(name=name,image=validate_sprite(data))
                emojis.append(emoji)
                results[key]="created"
            except Exception as exc:
                results[key]=type(exc).__name__
    live=await bot.fetch_application_emojis()
    missing=bind_application_sprites(live)
    return results,missing
