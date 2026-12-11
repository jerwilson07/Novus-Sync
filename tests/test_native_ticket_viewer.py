import io
import json
import unittest
import zipfile
from aiohttp.test_utils import TestClient,TestServer
from native_ticket_viewer import Transcript
from native_ticket_viewer_web import create_app,valid_origin
from native_ticket_archive import digest

def example():
    data=b"imagebytes"
    item={"id":42,"name":"<script>bad</script>.png","size":len(data),
          "archive_path":"attachments/3/42","content_type":"image/png","sha256":digest(data)}
    manifest={"ticket_number":7,"kind":"support","messages":[{"id":3,"display_name":"<img src=evil>","created_at":"2026-12-10",
              "content":"<script>alert(1)</script>","embeds":[{"title":"<b>unsafe</b>","image":{"url":"https://evil.example/x"}}],
              "attachments":[item]}]}
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w") as z:
        z.writestr("transcript.json",json.dumps(manifest))
        z.writestr(item["archive_path"],data)
    return out.getvalue()

class TranscriptTests(unittest.TestCase):
    def test_escapes_untrusted_content_and_uses_local_attachments(self):
        transcript=Transcript(example(),7)
        rendered=transcript.render()
        self.assertNotIn("<script>",rendered)
        self.assertNotIn("evil.example",rendered)
        self.assertIn("&lt;script&gt;",rendered)
        self.assertIn('/tickets/7/attachments/3/42',rendered)
        self.assertEqual(transcript.attachment("attachments/3/42")[1],b"imagebytes")
        with self.assertRaises(KeyError):
            transcript.attachment("transcript.json")
        with self.assertRaises(ValueError):
            Transcript(example(),8)

    def test_https_origin_only(self):
        self.assertEqual(valid_origin("https://example.com/"),"https://example.com")
        for value in ("http://example.com","https://example.com/path","https://a:b@example.com"):
            with self.assertRaises(ValueError):
                valid_origin(value)

class ViewerWebTests(unittest.IsolatedAsyncioTestCase):
    async def test_anonymous_document_and_attachment_never_load_archive(self):
        calls=[]
        async def authorize(member):
            return False
        async def load(number):
            calls.append(number)
            return example()
        async with TestClient(TestServer(create_app("https://example.com","123","test-only",authorize,load))) as client:
            response=await client.get("/tickets/7",allow_redirects=False)
            self.assertEqual(response.status,302)
            self.assertEqual(response.headers["Location"],"/login/7")
            self.assertIn("no-store",response.headers["Cache-Control"])
            response=await client.get("/tickets/7/attachments/3/42",allow_redirects=False)
            self.assertEqual(response.status,401)
            response=await client.get("/oauth/callback?code=x&state=y",allow_redirects=False)
            self.assertEqual(response.status,403)
            self.assertEqual(calls,[])
            response=await client.get("/login/7",allow_redirects=False)
            self.assertEqual(response.status,302)
            self.assertIn("https://discord.com/oauth2/authorize?",response.headers["Location"])
            self.assertIn("scope=identify",response.headers["Location"])
            self.assertIn("HttpOnly",response.headers["Set-Cookie"])
            self.assertIn("Secure",response.headers["Set-Cookie"])
