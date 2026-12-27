# python -m unittest discover -s motorrad     (ohne Netz, ohne echte Wartezeit)
import contextlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from email.message import Message
from unittest import mock

from PIL import Image

import commons as C

BUSY = json.dumps({"error": {"code": "cirrussearch-too-busy-error"}}).encode()
LEER = json.dumps({"batchcomplete": ""}).encode()


def treffer(anzahl):
    return json.dumps({"query": {"pages": {str(i): {
        "title": f"File:{i}.jpg", "index": i, "imageinfo": [{
            "mime": "image/jpeg", "width": 3000, "height": 2000, "url": "https://x/o.jpg", "thumburl": "https://x/t.jpg",
            "extmetadata": {"LicenseShortName": {"value": "CC0"}}}]} for i in range(anzahl)}}}).encode()


def foto():
    puffer = io.BytesIO()
    Image.new("RGB", (192, 108)).save(puffer, "JPEG")
    return puffer.getvalue()


def http(code, retry=None):
    kopf = Message()
    if retry:
        kopf["Retry-After"] = retry
    return urllib.error.HTTPError("https://x", code, "x", kopf, None)


class Fotosuche(unittest.TestCase):
    def netz(self, *antworten):
        folge = [a if isinstance(a, Exception) else io.BytesIO(a) for a in antworten]
        self.abruf = self.enterContext(mock.patch.object(C.urllib.request, "urlopen", side_effect=folge))
        self.schlaf = self.enterContext(mock.patch.object(C.time, "sleep"))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def pausen(self):
        return [c.args[0] for c in self.schlaf.call_args_list]

    def programm(self, *begriffe):
        ordner = self.enterContext(tempfile.TemporaryDirectory())
        aus = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(sys, "argv", ["commons.py", json.dumps(begriffe), ordner, "m", "10"]), \
             mock.patch.object(sys, "stdout", aus):
            C.main()
            aus.flush()
            return json.loads(aus.buffer.getvalue())

    def test_ueberlastung_ist_nicht_null_treffer(self):
        self.netz(*[BUSY] * 5)
        with self.assertRaises(C.Ueberlastet):
            C.suche("Honda CB500F")
        self.assertEqual(self.pausen(), [5, 10, 20, 30])

    def test_treffer_nach_ueberlastung(self):
        self.netz(BUSY, http(429), treffer(2))
        self.assertEqual(len(C.suche("x")), 2)
        self.assertEqual(self.pausen(), [5, 20])  # nach 429 mindestens 20 s Abstand

    def test_retry_after(self):
        self.netz(http(429, "45"), LEER)
        self.assertEqual(C.suche("x"), [])
        self.assertEqual(self.pausen(), [45])

    def test_langes_retry_after_gibt_sofort_auf(self):
        self.netz(http(429, "600"))
        with self.assertRaises(C.Ueberlastet):
            C.suche("x")
        self.assertEqual(self.pausen(), [])

    def test_anderer_api_fehler_wird_nicht_wiederholt(self):
        self.netz(json.dumps({"error": {"code": "badvalue"}}).encode())
        with self.assertRaisesRegex(RuntimeError, "badvalue"):
            C.suche("x")

    def test_backend_fehler_gilt_als_ueberlastung(self):
        self.netz(json.dumps({"error": {"code": "cirrussearch-backend-error"}}).encode(), treffer(1))
        self.assertEqual(len(C.suche("x")), 1)

    def test_ueberlastung_wird_nicht_vom_letzten_fehler_verdeckt(self):
        self.netz(*[http(429)] * 4, TimeoutError())
        with self.assertRaises(C.Ueberlastet):
            C.suche("x")

    def test_anderer_api_fehler_ueberspringt_nur_den_begriff(self):
        self.netz(json.dumps({"error": {"code": "badvalue"}}).encode(), treffer(1), foto())
        self.assertEqual(len(self.programm("a", "b")), 1)

    def test_programm_meldet_ueberlastung_mit_exitcode_75(self):
        self.netz(*[BUSY] * 5, LEER)
        with self.assertRaises(SystemExit) as e:
            self.programm("a", "b")
        self.assertEqual(e.exception.code, 75)

    def test_programm_ohne_treffer_ist_leere_liste(self):
        self.netz(LEER)
        self.assertEqual(self.programm("a"), [])

    def test_genug_fotos_trotz_einer_ueberlasteten_suche(self):
        self.netz(*[BUSY] * 5, treffer(3), *[foto()] * 3)
        self.assertEqual(len(self.programm("a", "b")), 3)

    def test_ueberlastung_beim_herunterladen(self):
        self.netz(treffer(4), *[http(429)] * 5)  # ein sechster Abruf wäre ein Fehler: nach dem ersten Bild ist Schluss
        with self.assertRaises(SystemExit) as e:
            self.programm("a")
        self.assertEqual(e.exception.code, 75)
        self.assertEqual(self.abruf.call_count, 6)


if __name__ == "__main__":
    unittest.main()
