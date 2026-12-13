import time
import unittest
from unittest.mock import AsyncMock
from aiohttp.test_utils import TestClient, TestServer
from dink_membership_server import make_registry_app
from dink_membership_protocol import PATH, encode, sign, verify, MAX_RESPONSE, response_fields

class RegistryHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_request_and_replay(self):
        key=b"k"*32
        snapshot={"complete":True,"generated_at":int(time.time()),"accounts":[]}
        provider=AsyncMock(return_value=snapshot)
        async with TestClient(TestServer(make_registry_app(key,provider))) as client:
            nonce="a"*64
            body=encode({"nonce":nonce,"issued_at":int(time.time())})
            headers={"Content-Type":"application/json","X-Novus-Signature":sign(key,b"request",body)}
            response=await client.post(PATH,data=body,headers=headers)
            self.assertEqual(response.status,200)
            self.assertEqual(response_fields(verify(key,b"response",await response.read(),
                response.headers["X-Novus-Signature"],MAX_RESPONSE),nonce),snapshot)
            response=await client.post(PATH,data=body,headers=headers)
            self.assertEqual(response.status,409)
            response=await client.post(PATH,data=body,headers=dict(headers,**{"X-Novus-Signature":"0"*64}))
            self.assertEqual(response.status,401)
            provider.assert_awaited_once()

    async def test_unavailable_registry_fails_closed(self):
        key=b"k"*32
        provider=AsyncMock(return_value={"complete":False})
        async with TestClient(TestServer(make_registry_app(key,provider))) as client:
            body=encode({"nonce":"b"*64,"issued_at":int(time.time())})
            response=await client.post(PATH,data=body,headers={"Content-Type":"application/json",
                "X-Novus-Signature":sign(key,b"request",body)})
            self.assertEqual(response.status,503)
            self.assertEqual(await response.read(),b"")
