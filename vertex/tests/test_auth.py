import base64
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cryptography.exceptions import InvalidSignature  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding, rsa  # noqa: E402

import auth  # noqa: E402

PROJET = "projet-essai"
COMPTE = "compte-essai@projet-essai.example"


def unb64(texte: str) -> bytes:
    return base64.urlsafe_b64decode(texte + "=" * (-len(texte) % 4))


def ok(jeton="jeton-essai", expires=3600) -> tuple[int, bytes]:
    return 200, json.dumps({"access_token": jeton, "expires_in": expires}).encode()


class FakePost:
    """Remplace auth.post_form : note chaque appel, rend les réponses données en ordre."""

    def __init__(self, *reponses):
        self.reponses = list(reponses)
        self.appels = []

    def __call__(self, url, fields, timeout=auth.TIMEOUT):
        self.appels.append((url, dict(fields)))
        index = min(len(self.appels), len(self.reponses)) - 1
        return self.reponses[index]


class AccountTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cle = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.pem = cls.cle.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()).decode("ascii")

    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.path = os.path.join(self.dossier.name, "vertex.json")

    def compte(self, **changes):
        data = {"type": "service_account", "project_id": PROJET, "private_key_id": "kid-essai",
                "private_key": self.pem, "client_email": COMPTE,
                "token_uri": "https://example.invalid/token"}
        for champ, valeur in changes.items():
            if valeur is None:
                data.pop(champ, None)
            else:
                data[champ] = valeur
        return data

    def ecrit(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            if isinstance(data, str):
                f.write(data)
            else:
                json.dump(data, f)


class LoadAccountTest(AccountTest):
    def test_absent(self):
        with self.assertRaises(auth.AuthError) as cm:
            auth.load_account(self.path)
        self.assertEqual(str(cm.exception), "Aucun compte Vertex déposé.")

    def test_json_casse(self):
        self.ecrit("{pas du json")
        with self.assertRaises(auth.AuthError) as cm:
            auth.load_account(self.path)
        self.assertEqual(str(cm.exception), "Fichier de compte Vertex illisible.")

    def test_pas_un_objet(self):
        self.ecrit(["une", "liste"])
        with self.assertRaises(auth.AuthError):
            auth.load_account(self.path)

    def test_mauvais_type(self):
        self.ecrit(self.compte(type="authorized_user"))
        with self.assertRaises(auth.AuthError) as cm:
            auth.load_account(self.path)
        self.assertEqual(str(cm.exception), "Fichier de compte Vertex illisible.")

    def test_champ_manquant(self):
        for champ in ("project_id", "client_email", "private_key"):
            with self.subTest(champ=champ):
                self.ecrit(self.compte(**{champ: None}))
                with self.assertRaises(auth.AuthError) as cm:
                    auth.load_account(self.path)
                self.assertEqual(str(cm.exception), "Fichier de compte Vertex illisible.")

    def test_champ_vide(self):
        self.ecrit(self.compte(client_email="   "))
        with self.assertRaises(auth.AuthError):
            auth.load_account(self.path)

    def test_valide(self):
        self.ecrit(self.compte())
        account = auth.load_account(self.path)
        self.assertEqual(set(account), {"project_id", "client_email", "private_key", "private_key_id"})
        self.assertEqual(account["project_id"], PROJET)
        self.assertEqual(account["client_email"], COMPTE)
        self.assertEqual(account["private_key_id"], "kid-essai")

    def test_sans_private_key_id(self):
        self.ecrit(self.compte(private_key_id=None))
        self.assertEqual(auth.load_account(self.path)["private_key_id"], "")


class AssertionTest(AccountTest):
    def account(self, **changes):
        self.ecrit(self.compte(**changes))
        return auth.load_account(self.path)

    def test_trois_segments_entete_et_charge(self):
        jwt = auth.assertion(self.account(), 1000)
        parts = jwt.split(".")
        self.assertEqual(len(parts), 3)
        self.assertNotIn("=", jwt)
        entete = json.loads(unb64(parts[0]))
        charge = json.loads(unb64(parts[1]))
        self.assertEqual(entete, {"alg": "RS256", "typ": "JWT", "kid": "kid-essai"})
        self.assertEqual(charge, {"iss": COMPTE, "scope": auth.SCOPE, "aud": auth.TOKEN_URI,
                                  "iat": 1000, "exp": 1000 + auth.LIFETIME})

    def test_signature_verifiee(self):
        jwt = auth.assertion(self.account(), 1000)
        donnees, signature = jwt.rsplit(".", 1)
        self.cle.public_key().verify(unb64(signature), donnees.encode("ascii"),
                                     padding.PKCS1v15(), hashes.SHA256())
        # Une donnée modifiée ne passe plus.
        with self.assertRaises(InvalidSignature):
            self.cle.public_key().verify(unb64(signature), (donnees + "x").encode("ascii"),
                                         padding.PKCS1v15(), hashes.SHA256())

    def test_sans_kid_si_vide(self):
        jwt = auth.assertion(self.account(private_key_id=None), 1000)
        self.assertNotIn("kid", json.loads(unb64(jwt.split(".")[0])))

    def test_cle_illisible(self):
        account = self.account(private_key="-----BEGIN PRIVATE KEY-----\nzzz\n-----END PRIVATE KEY-----")
        with self.assertRaises(auth.AuthError) as cm:
            auth.assertion(account, 1000)
        self.assertEqual(str(cm.exception), "Clé privée du compte Vertex illisible.")

    def test_cle_non_pem(self):
        account = self.account(private_key="pas une clé")
        with self.assertRaises(auth.AuthError) as cm:
            auth.assertion(account, 1000)
        self.assertNotIn("pas une clé", str(cm.exception))


class PostFormTest(unittest.TestCase):
    def test_erreur_http_rendue_pas_levee(self):
        corps = io.BytesIO(b'{"error":"invalid_grant"}')
        erreur = urllib.error.HTTPError("https://example.invalid", 400, "Bad", {}, corps)
        with mock.patch("urllib.request.urlopen", side_effect=erreur):
            code, texte = auth.post_form("https://example.invalid/token", {"a": "b"})
        self.assertEqual(code, 400)
        self.assertEqual(texte, b'{"error":"invalid_grant"}')

    def test_reseau_coupe(self):
        with mock.patch("urllib.request.urlopen",
                        side_effect=urllib.error.URLError("hors ligne")):
            with self.assertRaises(auth.AuthError) as cm:
                auth.post_form("https://example.invalid/token", {"a": "b"})
        self.assertTrue(str(cm.exception).startswith("Google ne répond pas"))


class TokensTest(AccountTest):
    def setUp(self):
        super().setUp()
        self.ecrit(self.compte())
        self.now = [1_000_000]
        self.post = FakePost(ok())
        self.tokens = auth.Tokens(path=self.path, post=self.post, clock=lambda: self.now[0])

    def test_echange_reussi(self):
        self.assertEqual(self.tokens.get(), ("jeton-essai", PROJET))
        self.assertEqual(len(self.post.appels), 1)
        url, fields = self.post.appels[0]
        self.assertEqual(url, auth.TOKEN_URI)
        self.assertEqual(fields["grant_type"], "urn:ietf:params:oauth:grant-type:jwt-bearer")
        self.assertEqual(json.loads(unb64(fields["assertion"].split(".")[1]))["aud"], auth.TOKEN_URI)

    def test_token_uri_du_fichier_ignore(self):
        # Le fichier annonce une autre adresse : on n'y va jamais.
        self.tokens.get()
        self.assertEqual(self.post.appels[0][0], auth.TOKEN_URI)
        self.assertNotEqual(self.post.appels[0][0], "https://example.invalid/token")

    def test_jeton_garde(self):
        self.tokens.get()
        self.tokens.get()
        self.assertEqual(len(self.post.appels), 1)

    def test_renouvellement_avant_expiration_moins_marge(self):
        self.tokens.get()
        self.now[0] = 1_000_000 + auth.LIFETIME - auth.MARGIN - 1
        self.tokens.get()
        self.assertEqual(len(self.post.appels), 1)
        self.now[0] = 1_000_000 + auth.LIFETIME - auth.MARGIN
        self.tokens.get()
        self.assertEqual(len(self.post.appels), 2)

    def test_invalidate(self):
        self.tokens.get()
        self.tokens.invalidate()
        self.tokens.get()
        self.assertEqual(len(self.post.appels), 2)

    def test_fichier_remplace(self):
        self.tokens.get()
        self.post.reponses = [ok("jeton-2")]
        self.ecrit(self.compte(project_id="autre-projet"))
        # Le système peut garder la même date de modification : on la force.
        os.utime(self.path, ns=(2_000_000_000, 2_000_000_000))
        self.assertEqual(self.tokens.get(), ("jeton-2", "autre-projet"))
        self.assertEqual(len(self.post.appels), 2)

    def test_refus_de_google(self):
        self.post.reponses = [(400, b'{"error":"invalid_grant","error_description":"Token expired"}')]
        with self.assertRaises(auth.AuthError) as cm:
            self.tokens.get()
        message = str(cm.exception)
        self.assertEqual(message, "Google a refusé le compte Vertex : Token expired")
        assertion = self.post.appels[0][1]["assertion"]
        self.assertNotIn(assertion, message)
        self.assertNotIn("PRIVATE KEY", message)
        self.assertNotIn(self.pem.splitlines()[1], message)

    def test_refus_sans_description(self):
        self.post.reponses = [(500, b"<html>panne</html>")]
        with self.assertRaises(auth.AuthError) as cm:
            self.tokens.get()
        self.assertEqual(str(cm.exception), "Google a refusé le compte Vertex : code 500")

    def test_reponse_sans_access_token(self):
        self.post.reponses = [(200, b'{"expires_in": 3600}')]
        with self.assertRaises(auth.AuthError):
            self.tokens.get()

    def test_compte_lu_sans_appel_reseau(self):
        self.assertEqual(self.tokens.account(), {"project": PROJET, "account": COMPTE})
        self.assertEqual(self.post.appels, [])

    def test_compte_absent(self):
        os.remove(self.path)
        with self.assertRaises(auth.AuthError):
            self.tokens.account()


if __name__ == "__main__":
    unittest.main()
