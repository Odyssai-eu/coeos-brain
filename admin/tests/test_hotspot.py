"""Tests du hotspot de premiere connexion. nmcli est simule : rien n'est lance."""
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ADMIN_DIR = Path(__file__).resolve().parent.parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))
import hotspot  # noqa: E402

CON = hotspot.CON
MAISON = "wlp3s0b1"
HOTSPOT = "wlx38a28cc23407"

DEV_SHOW = """GENERAL.DEVICE:wlp3s0b1
GENERAL.TYPE:wifi
GENERAL.STATE:30 (disconnected)
GENERAL.CONNECTION:

GENERAL.DEVICE:enp4s0f0
GENERAL.TYPE:ethernet
GENERAL.STATE:10 (unmanaged)
GENERAL.CONNECTION:
WIRED-PROPERTIES.CARRIER:on
IP4.ADDRESS[1]:192.168.86.107/24

GENERAL.DEVICE:veth81762f8
GENERAL.TYPE:ethernet
GENERAL.STATE:10 (unmanaged)
WIRED-PROPERTIES.CARRIER:on

Warning: nmcli (1.52.1) and NetworkManager (1.46.0) versions don't match.

GENERAL.DEVICE:docker0
GENERAL.TYPE:bridge
GENERAL.STATE:100 (connected)
GENERAL.CONNECTION:docker0
IP4.ADDRESS[1]:172.17.0.1/16

GENERAL.DEVICE:lo
GENERAL.TYPE:loopback
GENERAL.STATE:10 (unmanaged)
GENERAL.CONNECTION:
IP4.ADDRESS[1]:127.0.0.1/8

GENERAL.DEVICE:wlx38a28cc23407
GENERAL.TYPE:wifi
GENERAL.STATE:30 (disconnected)
GENERAL.CONNECTION:
"""


def sortie(reseau: bool, hotspot_actif: bool) -> str:
    """Sortie de `dev show` : cable en reseau ou non, hotspot allume ou non."""
    cable = ["GENERAL.DEVICE:enp4s0f0", "GENERAL.TYPE:ethernet",
             "GENERAL.STATE:100 (connected)" if reseau else "GENERAL.STATE:10 (unmanaged)",
             "GENERAL.CONNECTION:",
             "WIRED-PROPERTIES.CARRIER:" + ("on" if reseau else "off")]
    if reseau:
        cable.append("IP4.ADDRESS[1]:192.168.86.107/24")
    wlx = ["GENERAL.DEVICE:" + HOTSPOT, "GENERAL.TYPE:wifi",
           "GENERAL.STATE:100 (connected)" if hotspot_actif else "GENERAL.STATE:30 (disconnected)",
           "GENERAL.CONNECTION:" + (CON if hotspot_actif else "")]
    if hotspot_actif:
        wlx.append("IP4.ADDRESS[1]:10.42.0.1/24")
    maison = ["GENERAL.DEVICE:" + MAISON, "GENERAL.TYPE:wifi",
              "GENERAL.STATE:30 (disconnected)", "GENERAL.CONNECTION:"]
    return "\n\n".join("\n".join(b) for b in (maison, cable, wlx)) + "\n"


class FakeNmcli:
    """Double de run_nmcli. Enregistre les appels ; reponses selon un etat simple.

    interface=None : le profil coeos-hotspot est absent.
    codes / erreurs : code de retour et stderr par sous-commande ("dev show",
    "profile", "con add", "con down", ...).
    """

    def __init__(self, dev_show=DEV_SHOW, interface=None, codes=None, erreurs=None):
        self.dev_show = dev_show
        self.interface = interface
        self.codes = codes or {}
        self.erreurs = erreurs or {}
        self.calls = []

    @staticmethod
    def _cle(args):
        if "dev" in args:
            return "dev show"
        if "-g" in args:
            return "profile"
        return f"{args[0]} {args[1]}"

    def __call__(self, *args, timeout=60):
        self.calls.append(args)
        cle = self._cle(args)
        if cle == "profile":
            defaut = 0 if self.interface is not None else 10
            code = self.codes.get(cle, defaut)
            if code != 0:
                return code, "", "Error: unknown connection"
            return 0, self.interface + "\n", ""
        code = self.codes.get(cle, 0)
        if code != 0:
            return code, "", self.erreurs.get(cle, "")
        if cle == "dev show":
            return 0, self.dev_show, ""
        if cle == "con modify" and "connection.interface-name" in args:
            self.interface = valeur(args, "connection.interface-name")
        return 0, "", ""


def dev(nom, type_="wifi", state=30, connection="", carrier=None, ipv4=()):
    return {"device": nom, "type": type_, "state": state, "connection": connection,
            "carrier": carrier, "ipv4": list(ipv4)}


def valeur(args, cle):
    return args[args.index(cle) + 1]


def ticks(counts, fake, n):
    return [hotspot.tick(counts, run=fake) for _ in range(n)]


class DevicesTests(unittest.TestCase):
    def test_devices_lit_les_blocs_reels(self):
        devs = hotspot.devices(FakeNmcli())
        par_nom = {d["device"]: d for d in devs}
        self.assertEqual(list(par_nom), [MAISON, "enp4s0f0", "veth81762f8", "docker0", "lo", HOTSPOT])
        self.assertEqual(par_nom[MAISON]["type"], "wifi")
        self.assertEqual(par_nom[MAISON]["state"], 30)
        self.assertIsNone(par_nom[MAISON]["carrier"])
        self.assertEqual(par_nom["enp4s0f0"]["type"], "ethernet")
        self.assertEqual(par_nom["enp4s0f0"]["state"], 10)
        self.assertEqual(par_nom["enp4s0f0"]["carrier"], "on")
        self.assertEqual(par_nom["enp4s0f0"]["ipv4"], ["192.168.86.107/24"])
        self.assertEqual(par_nom["veth81762f8"]["ipv4"], [])
        self.assertEqual(par_nom["docker0"]["type"], "bridge")
        self.assertEqual(par_nom["docker0"]["state"], 100)
        self.assertEqual(par_nom["docker0"]["connection"], "docker0")
        self.assertEqual(par_nom["lo"]["connection"], "")

    def test_devices_ignore_la_ligne_parasite(self):
        devs = hotspot.devices(FakeNmcli())
        self.assertNotIn("Warning", [d["device"] for d in devs])
        self.assertEqual(len(devs), 6)

    def test_devices_code_erreur_leve_hotspot_error(self):
        fake = FakeNmcli(codes={"dev show": 1},
                         erreurs={"dev show": "Error: NetworkManager ne tourne pas\n"})
        with self.assertRaises(hotspot.HotspotError) as cm:
            hotspot.devices(fake)
        self.assertIn("NetworkManager ne répond pas", str(cm.exception))


class OnlineTests(unittest.TestCase):
    def test_online_cable_avec_adresse(self):
        devs = [dev("enp4s0f0", "ethernet", carrier="on", ipv4=["192.168.1.5/24"])]
        self.assertTrue(hotspot.online(devs, HOTSPOT))

    def test_online_cable_carrier_off_sans_adresse(self):
        devs = [dev("enp4s0f0", "ethernet", carrier="off")]
        self.assertFalse(hotspot.online(devs, HOTSPOT))

    def test_online_bridge_loopback_veth_ne_comptent_jamais(self):
        devs = [dev("docker0", "bridge", ipv4=["172.17.0.1/16"]),
                dev("lo", "loopback", ipv4=["127.0.0.1/8"]),
                dev("veth81762f8", "ethernet", carrier="on")]
        self.assertFalse(hotspot.online(devs, HOTSPOT))

    def test_online_wifi_client_connecte_avec_adresse(self):
        devs = [dev(MAISON, "wifi", state=100, ipv4=["192.168.86.20/24"])]
        self.assertTrue(hotspot.online(devs, HOTSPOT))

    def test_online_seule_la_carte_du_hotspot_a_une_adresse(self):
        devs = [dev(HOTSPOT, "wifi", state=100, connection=CON, ipv4=["10.42.0.1/24"])]
        self.assertFalse(hotspot.online(devs, HOTSPOT))

    def test_online_adresse_169_254_seule_ne_compte_pas(self):
        devs = [dev("enp4s0f0", "ethernet", carrier="on", ipv4=["169.254.12.3/16"])]
        self.assertFalse(hotspot.online(devs, HOTSPOT))


class PickInterfaceTests(unittest.TestCase):
    def test_pick_prefere_la_carte_wlx(self):
        devs = [dev(HOTSPOT), dev(MAISON)]
        self.assertEqual(hotspot.pick_interface(devs), HOTSPOT)

    def test_pick_sans_wlx_prend_la_derniere(self):
        devs = [dev("wlp3s0b1"), dev("wlp3s0b2")]
        self.assertEqual(hotspot.pick_interface(devs), "wlp3s0b2")

    def test_pick_une_seule_carte_wifi_leve_erreur(self):
        with self.assertRaises(hotspot.HotspotError):
            hotspot.pick_interface([dev(MAISON)])

    def test_pick_wlx_connectee_prend_l_autre(self):
        devs = [dev(HOTSPOT, state=100), dev(MAISON, state=30)]
        self.assertEqual(hotspot.pick_interface(devs), MAISON)

    def test_pick_toutes_connectees_leve_erreur(self):
        devs = [dev(HOTSPOT, state=100), dev(MAISON, state=100)]
        with self.assertRaises(hotspot.HotspotError):
            hotspot.pick_interface(devs)


class ClientInterfaceTests(unittest.TestCase):
    def test_client_jamais_la_carte_du_hotspot(self):
        devs = [dev(HOTSPOT, state=100), dev(MAISON, state=30)]
        self.assertEqual(hotspot.client_interface(devs, HOTSPOT), MAISON)

    def test_client_prefere_la_connectee(self):
        devs = [dev(MAISON, state=30), dev("wlx2", state=100)]
        self.assertEqual(hotspot.client_interface(devs, HOTSPOT), "wlx2")

    def test_client_none_s_il_n_y_en_a_pas_d_autre(self):
        devs = [dev(HOTSPOT, state=100)]
        self.assertIsNone(hotspot.client_interface(devs, HOTSPOT))


class ActiveTests(unittest.TestCase):
    def test_active_vrai_si_state_100_et_connexion_coeos(self):
        devs = [dev(HOTSPOT, state=100, connection=CON)]
        self.assertTrue(hotspot.active(devs, HOTSPOT))

    def test_active_faux_si_pas_connecte(self):
        devs = [dev(HOTSPOT, state=30, connection=CON)]
        self.assertFalse(hotspot.active(devs, HOTSPOT))

    def test_active_faux_si_autre_connexion(self):
        devs = [dev(HOTSPOT, state=100, connection="Maison")]
        self.assertFalse(hotspot.active(devs, HOTSPOT))


class ValidatePasswordTests(unittest.TestCase):
    def test_validate_refuse_sept_caracteres(self):
        with self.assertRaises(hotspot.HotspotError):
            hotspot.validate_password("1234567")

    def test_validate_accepte_huit_caracteres(self):
        self.assertEqual(hotspot.validate_password("12345678"), "12345678")

    def test_validate_accepte_soixante_trois_caracteres(self):
        self.assertEqual(hotspot.validate_password("a" * 63), "a" * 63)

    def test_validate_refuse_soixante_quatre_caracteres(self):
        with self.assertRaises(hotspot.HotspotError):
            hotspot.validate_password("a" * 64)

    def test_validate_refuse_accent(self):
        with self.assertRaises(hotspot.HotspotError):
            hotspot.validate_password("motdepassé1")

    def test_validate_refuse_non_str(self):
        with self.assertRaises(hotspot.HotspotError):
            hotspot.validate_password(12345678)
        with self.assertRaises(hotspot.HotspotError):
            hotspot.validate_password(None)


class EnableTests(unittest.TestCase):
    def test_enable_sans_profil_cree_un_seul_profil_ap(self):
        fake = FakeNmcli(interface=None)
        hotspot.enable("motdepasse123", run=fake)
        adds = [c for c in fake.calls if c[:2] == ("con", "add")]
        self.assertEqual(len(adds), 1)
        args = adds[0]
        self.assertEqual(valeur(args, "ifname"), HOTSPOT)
        self.assertEqual(valeur(args, "con-name"), CON)
        self.assertEqual(valeur(args, "802-11-wireless.mode"), "ap")
        self.assertEqual(valeur(args, "ipv4.method"), "shared")
        self.assertEqual(valeur(args, "autoconnect"), "no")
        self.assertEqual(valeur(args, "ssid"), "coeos-hotspot")
        self.assertEqual(valeur(args, "wifi-sec.psk"), "motdepasse123")

    def test_enable_cree_un_hotspot_en_wpa2_seul(self):
        # Sans "pmf disable", NetworkManager annonce aussi le WPA3 et les
        # appareils Apple refusent le mot de passe (vu sur la box le 2026-12-05).
        fake = FakeNmcli(interface=None)
        hotspot.enable("motdepasse123", run=fake)
        args = [c for c in fake.calls if c[:2] == ("con", "add")][0]
        self.assertEqual(valeur(args, "wifi-sec.pmf"), "disable")
        self.assertEqual(valeur(args, "wifi-sec.key-mgmt"), "wpa-psk")

    def test_enable_mot_de_passe_trop_court_n_appelle_rien(self):
        fake = FakeNmcli(interface=None)
        with self.assertRaises(hotspot.HotspotError):
            hotspot.enable("court", run=fake)
        self.assertEqual(fake.calls, [])

    def test_enable_avec_profil_modifie_le_mot_de_passe_puis_coupe(self):
        fake = FakeNmcli(interface=HOTSPOT)
        hotspot.enable("motdepasse123", run=fake)
        # Le changement de mot de passe remet aussi un ancien profil en WPA2 seul.
        self.assertIn(("con", "modify", CON, "wifi-sec.psk", "motdepasse123",
                       "wifi-sec.pmf", "disable"), fake.calls)
        self.assertIn(("con", "down", CON), fake.calls)
        self.assertEqual([c for c in fake.calls if c[:2] == ("con", "add")], [])

    def test_enable_echec_nmcli_ne_fuit_pas_le_mot_de_passe(self):
        fake = FakeNmcli(interface=None, codes={"con add": 8},
                         erreurs={"con add": "Error: profil refusé avec motdepasse123 comme psk\n"})
        with self.assertRaises(hotspot.HotspotError) as cm:
            hotspot.enable("motdepasse123", run=fake)
        message = str(cm.exception)
        self.assertNotIn("motdepasse123", message)
        self.assertIn("***", message)


class DisableTests(unittest.TestCase):
    def test_disable_coupe_puis_supprime(self):
        fake = FakeNmcli(interface=HOTSPOT)
        hotspot.disable(run=fake)
        i_down = fake.calls.index(("con", "down", CON))
        i_delete = fake.calls.index(("con", "delete", CON))
        self.assertLess(i_down, i_delete)

    def test_disable_sans_profil_ne_supprime_rien(self):
        fake = FakeNmcli(interface=None)
        hotspot.disable(run=fake)
        self.assertNotIn(("con", "delete", CON), fake.calls)


class StatusTests(unittest.TestCase):
    def test_status_ne_contient_jamais_le_mot_de_passe(self):
        fake = FakeNmcli(interface=HOTSPOT)
        renvoye = hotspot.enable("motdepasse123", run=fake)
        st = hotspot.status(run=fake)
        for resultat in (renvoye, st):
            self.assertNotIn("motdepasse123", repr(resultat))
            for cle in resultat:
                self.assertNotIn("psk", cle)

    def test_status_desactive_sans_profil(self):
        fake = FakeNmcli(interface=None)
        st = hotspot.status(run=fake)
        self.assertFalse(st["enabled"])
        self.assertIsNone(st["interface"])
        self.assertTrue(st["available"])
        self.assertEqual(set(st), {"available", "enabled", "active", "ssid", "interface", "online"})


class TickTests(unittest.TestCase):
    def test_tick_sans_profil_ne_lit_que_le_profil(self):
        fake = FakeNmcli(interface=None)
        counts = {"online": 2, "offline": 1}
        self.assertIsNone(hotspot.tick(counts, run=fake))
        self.assertEqual(counts, {"online": 0, "offline": 0})
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("-g", fake.calls[0])

    def test_tick_hors_reseau_allume_au_troisieme_regard(self):
        fake = FakeNmcli(dev_show=sortie(False, False), interface=HOTSPOT)
        counts = {"online": 0, "offline": 0}
        self.assertEqual(ticks(counts, fake, 3), [None, None, "up"])
        ups = [c for c in fake.calls if c[:2] == ("con", "up")]
        self.assertEqual(ups, [("con", "up", CON)])

    def test_tick_hotspot_actif_hors_reseau_ne_relance_pas(self):
        fake = FakeNmcli(dev_show=sortie(False, True), interface=HOTSPOT)
        counts = {"online": 0, "offline": 0}
        self.assertEqual(ticks(counts, fake, 5), [None] * 5)
        self.assertEqual([c for c in fake.calls if c[:2] == ("con", "up")], [])

    def test_tick_en_reseau_hotspot_actif_eteint_au_deuxieme_regard(self):
        fake = FakeNmcli(dev_show=sortie(True, True), interface=HOTSPOT)
        counts = {"online": 0, "offline": 0}
        self.assertEqual(ticks(counts, fake, 2), [None, "down"])
        downs = [c for c in fake.calls if c[:2] == ("con", "down")]
        self.assertEqual(downs, [("con", "down", CON)])

    def test_tick_en_reseau_hotspot_eteint_ne_fait_rien(self):
        fake = FakeNmcli(dev_show=sortie(True, False), interface=HOTSPOT)
        counts = {"online": 0, "offline": 0}
        self.assertEqual(ticks(counts, fake, 5), [None] * 5)
        self.assertEqual([c for c in fake.calls if c[:2] in (("con", "up"), ("con", "down"))], [])

    def test_tick_retour_reseau_remet_le_compteur_a_zero(self):
        fake = FakeNmcli(dev_show=sortie(False, False), interface=HOTSPOT)
        counts = {"online": 0, "offline": 0}
        resultats = ticks(counts, fake, 2)           # hors reseau x2
        fake.dev_show = sortie(True, False)
        resultats += ticks(counts, fake, 1)          # retour au reseau
        fake.dev_show = sortie(False, False)
        resultats += ticks(counts, fake, 2)          # hors reseau x2 : pas encore assez
        self.assertEqual(resultats, [None] * 5)
        self.assertEqual([c for c in fake.calls if c[:2] == ("con", "up")], [])


class CleRemplaceeTests(unittest.TestCase):
    """La cle wifi USB a ete changee : son nom, qui porte son adresse, a change."""

    NOUVELLE = "wlx8c882b00022b"

    def sortie(self, reseau):
        return sortie(reseau, False).replace(HOTSPOT, self.NOUVELLE)

    def modifs(self, fake):
        return [c for c in fake.calls if c[:2] == ("con", "modify")]

    def test_rebind_garde_la_carte_encore_branchee(self):
        fake = FakeNmcli()
        devs = [dev(MAISON), dev(HOTSPOT)]
        self.assertEqual(hotspot.rebind(HOTSPOT, devs, run=fake), HOTSPOT)
        self.assertEqual(fake.calls, [])

    def test_tick_passe_le_profil_sur_la_nouvelle_cle(self):
        fake = FakeNmcli(dev_show=self.sortie(True), interface=HOTSPOT)
        counts = {"online": 0, "offline": 0}
        with self.assertLogs("admin.hotspot", "WARNING"):
            self.assertEqual(ticks(counts, fake, 3), [None] * 3)
        self.assertEqual(self.modifs(fake), [
            ("con", "modify", CON, "connection.interface-name", self.NOUVELLE)])

    def test_tick_hors_reseau_allume_sur_la_nouvelle_cle(self):
        fake = FakeNmcli(dev_show=self.sortie(False), interface=HOTSPOT)
        counts = {"online": 0, "offline": 0}
        with self.assertLogs("admin.hotspot", "WARNING"):
            self.assertEqual(ticks(counts, fake, 3), [None, None, "up"])
        self.assertEqual(fake.interface, self.NOUVELLE)
        self.assertEqual(len(self.modifs(fake)), 1)

    def test_tick_cle_debranchee_ne_prend_pas_la_carte_de_la_maison(self):
        seule = "\n\n".join(b for b in sortie(False, False).split("\n\n")
                            if HOTSPOT not in b)
        fake = FakeNmcli(dev_show=seule, interface=HOTSPOT)
        with self.assertRaises(hotspot.HotspotError) as cm:
            hotspot.tick({"online": 0, "offline": 0}, run=fake)
        self.assertIn("deux cartes wifi", str(cm.exception))
        self.assertEqual(self.modifs(fake), [])
        self.assertEqual(fake.interface, HOTSPOT)

    def test_rebind_echec_nmcli_leve_hotspot_error(self):
        fake = FakeNmcli(codes={"con modify": 1}, erreurs={"con modify": "Error: refus"})
        with self.assertRaises(hotspot.HotspotError):
            hotspot.rebind(HOTSPOT, [dev(MAISON), dev(self.NOUVELLE)], run=fake)


class WatchTests(unittest.TestCase):
    def test_watch_arret_deja_pose_rend_tout_de_suite(self):
        stop = threading.Event()
        stop.set()
        fake = FakeNmcli()
        hotspot.watch(stop, run=fake)
        self.assertEqual(fake.calls, [])

    def test_watch_une_exception_ne_fait_pas_sortir_la_boucle(self):
        class Arret:
            def __init__(self):
                self.reponses = [False, False, True]

            def wait(self, timeout):
                return self.reponses.pop(0)

        appels = []

        def casse(*args, timeout=60):
            appels.append(args)
            raise RuntimeError("panne")

        with mock.patch.object(hotspot, "CHECK_EVERY", 0), \
                self.assertLogs("admin.hotspot", "WARNING") as cm:
            hotspot.watch(Arret(), run=casse)
        self.assertEqual(len(appels), 2)
        self.assertEqual(len(cm.output), 1)


if __name__ == "__main__":
    unittest.main()
