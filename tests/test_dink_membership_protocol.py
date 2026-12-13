import unittest
from dink_membership_protocol import *
class TransportTests(unittest.TestCase):
    def test_signed_nonce_and_purpose(self):
        key=b"x"*32
        nonce="a"*64
        body=encode({"nonce":nonce,"issued_at":100})
        sig=sign(key,b"request",body)
        self.assertEqual(request_fields(verify(key,b"request",body,sig,MAX_REQUEST),100),nonce)
        for purpose,raw,s in [(b"response",body,sig),(b"request",body+b" ",sig),(b"request",body,"0"*64)]:
            with self.assertRaises(ValueError):
                verify(key,purpose,raw,s,MAX_REQUEST)
        with self.assertRaises(ValueError):
            request_fields({"nonce":nonce,"issued_at":100},131)
        response={"nonce":nonce,"issued_at":100,"snapshot":{"complete":True}}
        self.assertEqual(response_fields(response,nonce,100),{"complete":True})
        with self.assertRaises(ValueError):
            response_fields(response,"b"*64,100)
        with self.assertRaises(ValueError):
            response_fields(response,nonce,131)
    def test_duplicate_keys_and_limits(self):
        key=b"x"*32
        body=b'{"x":1,"x":2}'
        with self.assertRaises(ValueError):
            verify(key,b"request",body,sign(key,b"request",body),MAX_REQUEST)
        with self.assertRaises(ValueError):
            verify(key,b"request",body,sign(key,b"request",body),1)
        with self.assertRaises(ValueError):
            sign(b"short",b"request",body)
