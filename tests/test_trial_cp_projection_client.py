import unittest
from unittest.mock import patch
from types import SimpleNamespace as Obj
import json
from trial_cp_projection_client import projection_provider
from novus_roles import GUILD_ID

class AsyncContext:
    def __init__(self,value): self.value=value
    async def __aenter__(self): return self.value
    async def __aexit__(self,*args): pass

class Stream:
    def __init__(self,raw): self.raw=raw
    async def iter_chunked(self,size):
        for i in range(0,len(self.raw),size):
            yield self.raw[i:i+size]

class ClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env={"CP_TRIAL_NOTICE_ENABLED":"true","CP_TRIAL_PROJECTION_CLIENT_ENABLED":"true",
            "CP_TRIAL_PROJECTION_HTTPS_HOST":"example.invalid",
            "CP_TRIAL_PROJECTION_HTTPS_URL":"https://example.invalid/contributions/trial-projection",
            "CP_TRIAL_PROJECTION_TOKEN":"a"*64,"CP_APEX_EVIDENCE_HTTPS_TOKEN":"b"*64}
        self.data={"guild_id":GUILD_ID,"discord_id":20,"episode_id":7,"observed_at":1000,
            "membership_observed_at":999,"deadline":2000,"trial_points":250,"lifetime_points":600,
            "required_trial_points":300}

    def test_disabled_and_bad_scope(self):
        self.assertIsNone(projection_provider({}))
        for overrides in ({"CP_TRIAL_PROJECTION_TOKEN":"b"*64},{"CP_TRIAL_PROJECTION_HTTPS_URL":"http://example.invalid/contributions/trial-projection"},{"CP_TRIAL_PROJECTION_HTTPS_HOST":"example.invalid/else"}):
            with self.assertRaises(ValueError):
                projection_provider(dict(self.env,**overrides))

    async def fetch(self,raw,status=200,review_deadline=None):
        response=Obj(status=status,content_type="application/json",content=Stream(raw))
        calls=[]
        def post(url,**kwargs):
            calls.append((url,kwargs))
            return AsyncContext(response)
        with patch("trial_cp_projection_client.aiohttp.ClientSession",return_value=AsyncContext(Obj(post=post))),patch("trial_cp_projection_client.time.time",return_value=1000):
            result=await projection_provider(self.env)(20,7,review_deadline=review_deadline)
        expected={"discord_id":20,"episode_id":7}
        if review_deadline is not None:
            expected["review_deadline"]=review_deadline
        self.assertEqual(calls[0][1]["json"],expected)
        self.assertFalse(calls[0][1]["allow_redirects"])
        return result

    async def test_valid_and_reject_mismatch_stale_redirect_oversized(self):
        self.assertEqual(await self.fetch(json.dumps(self.data).encode()),self.data)
        for data in (dict(self.data,episode_id=8),dict(self.data,observed_at=800),dict(self.data,trial_points=601)):
            with self.assertRaises(ValueError):
                await self.fetch(json.dumps(data).encode())
        with self.assertRaises(ValueError):
            await self.fetch(b"{}",status=302)
        with self.assertRaises(ValueError):
            await self.fetch(b"x"*4097)
        with self.assertRaises(ValueError):
            await self.fetch(b'{"episode_id":7,"episode_id":8}')

    async def test_expired_review_requires_exact_deadline(self):
        expired=dict(self.data,deadline=999)
        self.assertEqual(await self.fetch(json.dumps(expired).encode(),review_deadline=999),expired)
        with self.assertRaises(ValueError):
            await self.fetch(json.dumps(expired).encode())
        with self.assertRaises(ValueError):
            await self.fetch(json.dumps(expired).encode(),review_deadline=998)
