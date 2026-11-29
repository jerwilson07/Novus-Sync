import unittest
from types import SimpleNamespace
from clan_chat_spelling import extract_senders, linked_roster_names, trusted_message

class ClanChatSpellingTests(unittest.TestCase):
    def test_actual_sender_not_chat_or_broadcast(self):
        content=(" <:rank:123> **One Wise Nut**: gz **NotSender**: hello\n"
                 "<:rank:123><:gim:456> **GIM Jaeyos**: hi\n"
                 "<:pb:789> Klown666 has achieved a new PB\n"
                 "**fat solo cox**: \\*\\*Spoof\\*\\*: no\n"
                 "random **OtherName**: no")
        self.assertEqual(list(extract_senders(content)),["One Wise Nut","GIM Jaeyos","fat solo cox"])
    def test_roster_identity_must_be_linked_and_unique(self):
        def row(i,n):
            return {"player":{"id":i,"username":n}}
        self.assertEqual(linked_roster_names([row(1,"wise nut"),row(2,"wise nut"),row(3,"vecs"),row(4,"other")],{1,2,3}),{"vecs":{"id":3,"username":"vecs"}})
    def test_only_configured_webhook(self):
        for webhook_id,name,expected in [(1,"NovusChat",True),(2,"NovusChat",False),(None,"NovusChat",False),(1,"Other",False)]:
            msg=SimpleNamespace(webhook_id=webhook_id,author=SimpleNamespace(name=name))
            self.assertEqual(trusted_message(msg,1),expected)
