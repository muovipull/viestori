from datetime import datetime
import json
import os
import secrets
import time
import unicodedata
import uuid
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)

_env_secret_key = os.environ.get("FLASK_SECRET_KEY", "").strip()
if _env_secret_key:
  app.secret_key = _env_secret_key
else:
  app.secret_key = secrets.token_hex(32)
  print(
      "VAROITUS: FLASK_SECRET_KEY ei ole asetettu; istunnot ja lukitut tunnukset nollautuvat palvelimen käynnistyksessä."
  )

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("HTTPS_ENABLED") == "1",
)

ADMIN_KAYTTAJA = os.environ.get("ADMIN_KAYTTAJA", "admin").strip()
_raaka_admin_salasana = os.environ.get("ADMIN_SALASANA", "")
ADMIN_SALASANA_TIIVISTE = (
    generate_password_hash(_raaka_admin_salasana)
    if _raaka_admin_salasana
    else None
)

VIESTIT_TIEDOSTO = os.path.join(BASE_DIR, "viestit.json")
KAYTTAJAT_TIEDOSTO = os.path.join(BASE_DIR, "kayttajat.json")
LUKITUT_TUNNUKSET_TIEDOSTO = os.path.join(BASE_DIR, "lukitut_tunnukset.json")
KIELLETYT_SANAT_TIEDOSTO = os.path.join(BASE_DIR, "kielletyt_sanat.json")
DM_TIEDOSTO = os.path.join(BASE_DIR, "dm.json")

AKTIIVISET = {}  # uid -> {"aika": float, "nimi": str}
VIIME_LAHETYS = {}  # uid -> float


def lataa_json(polku, oletus):
  if not os.path.exists(polku):
    return oletus
  with open(polku, "r", encoding="utf-8") as f:
    try:
      return json.load(f)
    except json.JSONDecodeError:
      return oletus


def tallenna_json(polku, data):
  valiaikainen = polku + ".tmp"
  with open(valiaikainen, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
  os.replace(valiaikainen, polku)


def lataa_viestit():
  return lataa_json(VIESTIT_TIEDOSTO, [])


def tallenna_viestit(viestit):
  tallenna_json(VIESTIT_TIEDOSTO, viestit)


def lataa_kayttajat():
  return lataa_json(KAYTTAJAT_TIEDOSTO, {})


def tallenna_kayttajat(kayttajat):
  tallenna_json(KAYTTAJAT_TIEDOSTO, kayttajat)


def lataa_lukitut_tunnukset():
  return lataa_json(LUKITUT_TUNNUKSET_TIEDOSTO, [])


def tallenna_lukitut_tunnukset(lista):
  tallenna_json(LUKITUT_TUNNUKSET_TIEDOSTO, sorted(set(lista)))


def lataa_kielletyt_sanat():
  return lataa_json(KIELLETYT_SANAT_TIEDOSTO, [])


def tallenna_kielletyt_sanat(lista):
  tallenna_json(KIELLETYT_SANAT_TIEDOSTO, sorted(set(lista)))


def lataa_dm():
  return lataa_json(DM_TIEDOSTO, [])


def tallenna_dm(viestit):
  tallenna_json(DM_TIEDOSTO, viestit)


def normalisoi_teksti(teksti):
  siisti = unicodedata.normalize("NFKC", teksti)
  return "".join(
      ch for ch in siisti if not unicodedata.category(ch).startswith("C")
  )


def normalisoi_tunnus(nimi):
  return normalisoi_teksti(nimi).strip()


def tunnus_avain(nimi):
  return normalisoi_tunnus(nimi).casefold()


def hae_uid():
  if "uid" not in session:
    session["uid"] = str(uuid.uuid4())
  return session["uid"]


def onko_admin():
  return session.get("on_admin") is True and ADMIN_SALASANA_TIIVISTE is not None


def onko_tunnus_lukittu_pois(nimi):
  if not nimi:
    return False
  return tunnus_avain(nimi) in set(lataa_lukitut_tunnukset())


def loytyyko_kielletty_sana(teksti):
  if not teksti:
    return None
  teksti_pieni = normalisoi_teksti(teksti).casefold()
  for sana in lataa_kielletyt_sanat():
    sana_pieni = normalisoi_teksti(sana).strip().casefold()
    if sana_pieni and sana_pieni in teksti_pieni:
      return sana
  return None


def siivoa_aktiiviset():
  nyt = time.time()
  vanhat = [k for k, t in AKTIIVISET.items() if nyt - t["aika"] > 60]
  for k in vanhat:
    del AKTIIVISET[k]


def paivita_aktiivinen(uid, nimi=""):
  siivoa_aktiiviset()
  nyt = time.time()
  AKTIIVISET[uid] = {"aika": nyt, "nimi": nimi}
  return len(AKTIIVISET)


def onko_tunnus_varattu(ehdotus, oma_uid):
  avain = tunnus_avain(ehdotus)
  if not avain or len(avain) < 2 or len(avain) > 24:
    return True

  if avain == tunnus_avain(ADMIN_KAYTTAJA):
    return True

  if avain in set(lataa_lukitut_tunnukset()):
    return True

  kayttajat = lataa_kayttajat()
  for uid, tiedot in kayttajat.items():
    if uid != oma_uid and tiedot.get("avain") == avain:
      return True

  for tiedot in AKTIIVISET.values():
    if tiedot.get("nimi") and tunnus_avain(tiedot["nimi"]) == avain:
      return True

  for v in lataa_viestit():
    if (
        v.get("lahettaja_uid") != oma_uid
        and tunnus_avain(v.get("kayttaja", "")) == avain
    ):
      return True

  return False


def vari_kayttajalle(nimi):
  varit = ["#1b5e20", "#0d47a1", "#880e4f", "#e65100", "#37474f", "#4a148c"]
  summa = sum(ord(c) for c in nimi)
  return varit[summa % len(varit)]


def hae_kayttajaluettelo(oma_tunnus=""):
  kayttajat = lataa_kayttajat()
  viestit = lataa_viestit()
  dm_viestit = lataa_dm()
  lukitut = set(lataa_lukitut_tunnukset())
  oma_avain = tunnus_avain(oma_tunnus)

  nimet_avaimella = {}
  for tiedot in kayttajat.values():
    n = normalisoi_tunnus(tiedot.get("nimi", ""))
    av = tunnus_avain(n)
    if av and av not in lukitut and av != oma_avain:
      nimet_avaimella.setdefault(av, n)

  for tiedot in AKTIIVISET.values():
    n = normalisoi_tunnus(tiedot.get("nimi", ""))
    av = tunnus_avain(n)
    if av and av not in lukitut and av != oma_avain:
      nimet_avaimella.setdefault(av, n)

  for v in viestit:
    n = normalisoi_tunnus(v.get("kayttaja", ""))
    av = tunnus_avain(n)
    if av and av not in lukitut and av != oma_avain:
      nimet_avaimella.setdefault(av, n)

  for d in dm_viestit:
    for kentta in ("lahettaja", "vastaanottaja"):
      n = normalisoi_tunnus(d.get(kentta, ""))
      av = tunnus_avain(n)
      if av and av not in lukitut and av != oma_avain:
        nimet_avaimella.setdefault(av, n)

  return sorted(nimet_avaimella.values(), key=lambda x: x.casefold())


def suodata_dm_keskustelu(oma_tunnus, kumppani):
  oma_av = tunnus_avain(oma_tunnus)
  kumppani_av = tunnus_avain(kumppani)
  if not oma_av or not kumppani_av:
    return []

  keskustelu = []
  for d in lataa_dm():
    lahettaja = d.get("lahettaja", "")
    vastaanottaja = d.get("vastaanottaja", "")
    l_av = tunnus_avain(lahettaja)
    v_av = tunnus_avain(vastaanottaja)
    if (l_av == oma_av and v_av == kumppani_av) or (
        l_av == kumppani_av and v_av == oma_av
    ):
      keskustelu.append({
          "id": d.get("id"),
          "lahettaja": lahettaja,
          "vastaanottaja": vastaanottaja,
          "teksti": d.get("teksti", ""),
          "aika": d.get("aika", ""),
          "on_oma": l_av == oma_av,
          "nimi_vari": vari_kayttajalle(lahettaja or "Tuntematon"),
      })
  return keskustelu


@app.route("/", methods=["GET"])
def etusivu():
  uid = hae_uid()
  kayttajat = lataa_kayttajat()

  oma_tunnus = kayttajat.get(uid, {}).get("nimi", "").strip()
  if oma_tunnus:
    session["kayttaja"] = oma_tunnus
  elif "kayttaja" in session:
    session.pop("kayttaja", None)

  tunnus_estetty = onko_tunnus_lukittu_pois(oma_tunnus)
  aktiiviset_lkm = paivita_aktiivinen(uid, oma_tunnus)

  viestit = lataa_viestit()
  for v in viestit:
    v["on_oma"] = v.get("lahettaja_uid") == uid
    v["nimi_vari"] = vari_kayttajalle(v.get("kayttaja", "Tuntematon"))

  muokattava_id = request.args.get("muokkaa", "")
  virhe = session.pop("virhe", "")

  return render_template(
      "index.html",
      viestit=viestit,
      aktiiviset_lkm=aktiiviset_lkm,
      oma_tunnus=oma_tunnus,
      tunnus_estetty=tunnus_estetty,
      muokattava_id=muokattava_id,
      virhe=virhe,
  )


@app.route("/dm", methods=["GET", "POST"])
def dm_sivu():
  uid = hae_uid()
  kayttajat = lataa_kayttajat()
  oma_tunnus = kayttajat.get(uid, {}).get("nimi", "").strip()
  if oma_tunnus:
    session["kayttaja"] = oma_tunnus

  tunnus_estetty = onko_tunnus_lukittu_pois(oma_tunnus)
  aktiiviset_lkm = paivita_aktiivinen(uid, oma_tunnus)
  on_fetch = request.headers.get("X-Requested-With") == "fetch"

  if request.method == "POST":
    vastaanottaja = normalisoi_tunnus(
        request.form.get("vastaanottaja") or request.form.get("kanssa") or ""
    )
    teksti = request.form.get("viesti", "")

    if not oma_tunnus:
      msg = "Aseta ensin oma käyttäjätunnus etusivulla ennen yksityisviestin lähettämistä."
      if on_fetch:
        return jsonify({"ok": False, "virhe": msg}), 400
      session["virhe"] = msg
      return redirect(url_for("dm_sivu", kanssa=vastaanottaja))

    if tunnus_estetty:
      msg = "Käyttäjätunnuksesi on lukittu pois käytöstä."
      if on_fetch:
        return jsonify({"ok": False, "virhe": msg}), 403
      session["virhe"] = msg
      return redirect(url_for("dm_sivu", kanssa=vastaanottaja))

    if not vastaanottaja or len(vastaanottaja) < 2 or len(vastaanottaja) > 24:
      msg = "Valitse tai kirjoita kelvollinen vastaanottajan käyttäjätunnus (2–24 merkkiä)."
      if on_fetch:
        return jsonify({"ok": False, "virhe": msg}), 400
      session["virhe"] = msg
      return redirect(url_for("dm_sivu", kanssa=vastaanottaja))

    if tunnus_avain(vastaanottaja) == tunnus_avain(oma_tunnus):
      msg = "Et voi lähettää yksityisviestiä itsellesi."
      if on_fetch:
        return jsonify({"ok": False, "virhe": msg}), 400
      session["virhe"] = msg
      return redirect(url_for("dm_sivu", kanssa=vastaanottaja))

    if onko_tunnus_lukittu_pois(vastaanottaja):
      msg = "Vastaanottajan käyttäjätunnus on lukittu pois käytöstä."
      if on_fetch:
        return jsonify({"ok": False, "virhe": msg}), 400
      session["virhe"] = msg
      return redirect(url_for("dm_sivu", kanssa=vastaanottaja))

    if loytyyko_kielletty_sana(vastaanottaja) or loytyyko_kielletty_sana(teksti):
      msg = "Viesti tai vastaanottajatunnus sisältää kielletyn sanan."
      if on_fetch:
        return jsonify({"ok": False, "virhe": msg}), 400
      session["virhe"] = msg
      return redirect(url_for("dm_sivu", kanssa=vastaanottaja))

    if len(teksti) > 2000:
      msg = "Viesti on liian pitkä (enintään 2000 merkkiä)."
      if on_fetch:
        return jsonify({"ok": False, "virhe": msg}), 400
      session["virhe"] = msg
      return redirect(url_for("dm_sivu", kanssa=vastaanottaja))

    if not teksti.strip():
      msg = "Kirjoita viesti ennen lähettämistä."
      if on_fetch:
        return jsonify({"ok": False, "virhe": msg}), 400
      session["virhe"] = msg
      return redirect(url_for("dm_sivu", kanssa=vastaanottaja))

    nyt = time.time()
    edellinen = VIIME_LAHETYS.get(uid, 0)
    if nyt - edellinen < 2.0:
      msg = "Odota hetki ennen seuraavaa viestiä."
      if on_fetch:
        return jsonify({"ok": False, "virhe": msg}), 429
      session["virhe"] = msg
      return redirect(url_for("dm_sivu", kanssa=vastaanottaja))

    VIIME_LAHETYS[uid] = nyt
    dm_lista = lataa_dm()
    dm_lista.append({
        "id": str(uuid.uuid4()),
        "lahettaja_uid": uid,
        "lahettaja": oma_tunnus,
        "vastaanottaja": vastaanottaja,
        "teksti": teksti,
        "aika": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
    })
    tallenna_dm(dm_lista)

    if on_fetch:
      return jsonify({"ok": True})
    return redirect(url_for("dm_sivu", kanssa=vastaanottaja))

  kayttajalista = hae_kayttajaluettelo(oma_tunnus)
  valittu_kumppani = normalisoi_tunnus(request.args.get("kanssa", ""))
  if not valittu_kumppani and kayttajalista:
    valittu_kumppani = kayttajalista[0]

  keskustelu = suodata_dm_keskustelu(oma_tunnus, valittu_kumppani)
  virhe = session.pop("virhe", "")

  return render_template(
      "dm.html",
      oma_tunnus=oma_tunnus,
      tunnus_estetty=tunnus_estetty,
      aktiiviset_lkm=aktiiviset_lkm,
      kayttajalista=kayttajalista,
      valittu_kumppani=valittu_kumppani,
      keskustelu=keskustelu,
      virhe=virhe,
  )


@app.route("/api/dm", methods=["GET"])
def api_dm():
  uid = hae_uid()
  kayttajat = lataa_kayttajat()
  oma_tunnus = kayttajat.get(uid, {}).get("nimi", "").strip()
  tunnus_estetty = onko_tunnus_lukittu_pois(oma_tunnus)
  aktiiviset_lkm = paivita_aktiivinen(uid, oma_tunnus)
  kumppani = normalisoi_tunnus(request.args.get("kanssa", ""))

  return jsonify({
      "aktiiviset_lkm": aktiiviset_lkm,
      "tunnus_estetty": tunnus_estetty,
      "viestit": suodata_dm_keskustelu(oma_tunnus, kumppani),
  })


@app.route("/lukitse_tunnus", methods=["POST"])
def lukitse_tunnus():
  uid = hae_uid()
  kayttajat = lataa_kayttajat()

  if uid in kayttajat or session.get("kayttaja"):
    session["virhe"] = "Käyttäjätunnusta ei voi vaihtaa."
    return redirect(url_for("etusivu"))

  ehdotus = normalisoi_tunnus(request.form.get("uusi_tunnus", ""))
  if len(ehdotus) < 2 or len(ehdotus) > 24:
    session["virhe"] = "Käyttäjätunnuksen pituuden pitää olla 2–24 merkkiä."
    return redirect(url_for("etusivu"))

  if loytyyko_kielletty_sana(ehdotus):
    session["virhe"] = "Käyttäjätunnus sisältää kielletyn sanan."
    return redirect(url_for("etusivu"))

  if onko_tunnus_varattu(ehdotus, uid):
    session["virhe"] = f'Käyttäjätunnus "{ehdotus}" ei ole vapaana.'
    return redirect(url_for("etusivu"))

  kayttajat[uid] = {
      "nimi": ehdotus,
      "avain": tunnus_avain(ehdotus),
      "luotu": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
  }
  tallenna_kayttajat(kayttajat)
  session["kayttaja"] = ehdotus
  paivita_aktiivinen(uid, ehdotus)
  return redirect(url_for("etusivu"))


@app.route("/laheta", methods=["POST"])
def laheta():
  uid = hae_uid()
  kayttajat = lataa_kayttajat()
  oma_tunnus = kayttajat.get(uid, {}).get("nimi", "").strip()
  on_fetch = request.headers.get("X-Requested-With") == "fetch"

  if not oma_tunnus:
    msg = "Aseta ensin oma käyttäjätunnus ennen viestin lähettämistä."
    if on_fetch:
      return jsonify({"ok": False, "virhe": msg}), 400
    session["virhe"] = msg
    return redirect(url_for("etusivu"))

  if onko_tunnus_lukittu_pois(oma_tunnus):
    msg = "Käyttäjätunnuksesi on lukittu pois käytöstä."
    if on_fetch:
      return jsonify({"ok": False, "virhe": msg}), 403
    session["virhe"] = msg
    return redirect(url_for("etusivu"))

  nyt = time.time()
  edellinen = VIIME_LAHETYS.get(uid, 0)
  if nyt - edellinen < 2.0:
    msg = "Odota hetki ennen seuraavaa viestiä."
    if on_fetch:
      return jsonify({"ok": False, "virhe": msg}), 429
    session["virhe"] = msg
    return redirect(url_for("etusivu"))

  viesti_teksti = request.form.get("viesti", "")
  if len(viesti_teksti) > 2000:
    msg = "Viesti on liian pitkä (enintään 2000 merkkiä)."
    if on_fetch:
      return jsonify({"ok": False, "virhe": msg}), 400
    session["virhe"] = msg
    return redirect(url_for("etusivu"))

  if loytyyko_kielletty_sana(viesti_teksti):
    msg = "Viesti sisältää kielletyn sanan."
    if on_fetch:
      return jsonify({"ok": False, "virhe": msg}), 400
    session["virhe"] = msg
    return redirect(url_for("etusivu"))

  paivita_aktiivinen(uid, oma_tunnus)
  if viesti_teksti.strip():
    VIIME_LAHETYS[uid] = nyt
    uusi_viesti = {
        "id": str(uuid.uuid4()),
        "lahettaja_uid": uid,
        "kayttaja": oma_tunnus,
        "teksti": viesti_teksti,
        "aika": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
        "muokattu": False,
    }
    viestit = lataa_viestit()
    viestit.append(uusi_viesti)
    tallenna_viestit(viestit)

  if on_fetch:
    return jsonify({"ok": True})
  return redirect(url_for("etusivu"))


@app.route("/api/tila", methods=["GET"])
def api_tila():
  uid = hae_uid()
  kayttajat = lataa_kayttajat()
  oma_tunnus = kayttajat.get(uid, {}).get("nimi", "").strip()
  tunnus_estetty = onko_tunnus_lukittu_pois(oma_tunnus)
  aktiiviset_lkm = paivita_aktiivinen(uid, oma_tunnus)

  viestit = lataa_viestit()
  lista = []
  for v in reversed(viestit):
    lista.append({
        "id": v.get("id"),
        "kayttaja": v.get("kayttaja", "Tuntematon"),
        "teksti": v.get("teksti", ""),
        "aika": v.get("aika", ""),
        "muokattu": bool(v.get("muokattu", False)),
        "on_oma": v.get("lahettaja_uid") == uid,
        "nimi_vari": vari_kayttajalle(v.get("kayttaja", "Tuntematon")),
    })

  return jsonify({
      "aktiiviset_lkm": aktiiviset_lkm,
      "tunnus_estetty": tunnus_estetty,
      "viestit": lista,
  })


@app.route("/muokkaa/<viesti_id>", methods=["POST"])
def muokkaa(viesti_id):
  uid = hae_uid()
  kayttajat = lataa_kayttajat()
  oma_tunnus = kayttajat.get(uid, {}).get("nimi", "").strip()
  on_fetch = request.headers.get("X-Requested-With") == "fetch"

  if onko_tunnus_lukittu_pois(oma_tunnus):
    msg = "Käyttäjätunnuksesi on lukittu pois käytöstä."
    if on_fetch:
      return jsonify({"ok": False, "virhe": msg}), 403
    session["virhe"] = msg
    return redirect(url_for("etusivu"))

  uusi_teksti = request.form.get("uusi_teksti", "")
  if len(uusi_teksti) > 2000:
    msg = "Viesti on liian pitkä."
    if on_fetch:
      return jsonify({"ok": False, "virhe": msg}), 400
    session["virhe"] = msg
    return redirect(url_for("etusivu"))

  if not uusi_teksti.strip():
    msg = "Viesti ei voi olla tyhjä."
    if on_fetch:
      return jsonify({"ok": False, "virhe": msg}), 400
    session["virhe"] = msg
    return redirect(url_for("etusivu"))

  if loytyyko_kielletty_sana(uusi_teksti):
    msg = "Viesti sisältää kielletyn sanan."
    if on_fetch:
      return jsonify({"ok": False, "virhe": msg}), 400
    session["virhe"] = msg
    return redirect(url_for("etusivu"))

  viestit = lataa_viestit()
  muokattu = False
  for v in viestit:
    if v["id"] == viesti_id and v.get("lahettaja_uid") == uid:
      v["teksti"] = uusi_teksti
      v["aika"] = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
      v["muokattu"] = True
      muokattu = True
      break

  if muokattu:
    tallenna_viestit(viestit)
    if on_fetch:
      return jsonify({"ok": True})
  elif on_fetch:
    return jsonify({"ok": False, "virhe": "Viestiä ei löytynyt."}), 404

  return redirect(url_for("etusivu"))


@app.route("/poista/<viesti_id>", methods=["POST"])
def poista(viesti_id):
  uid = hae_uid()
  on_fetch = request.headers.get("X-Requested-With") == "fetch"
  viestit = lataa_viestit()
  uudet = [
      v
      for v in viestit
      if not (v["id"] == viesti_id and v.get("lahettaja_uid") == uid)
  ]
  poistettu = len(uudet) < len(viestit)
  if poistettu:
    tallenna_viestit(uudet)

  if on_fetch:
    if poistettu:
      return jsonify({"ok": True})
    return jsonify({"ok": False, "virhe": "Viestiä ei voitu poistaa."}), 400

  return redirect(url_for("etusivu"))


@app.route("/admin", methods=["GET", "POST"])
def admin_sivu():
  siivoa_aktiiviset()

  if request.method == "POST":
    toiminto = request.form.get("toiminto", "")

    if toiminto == "kirjaudu":
      kayttaja = normalisoi_tunnus(request.form.get("admin_kayttaja", ""))
      salasana = request.form.get("admin_salasana", "")

      if (
          ADMIN_SALASANA_TIIVISTE is not None
          and kayttaja == ADMIN_KAYTTAJA
          and salasana
          and check_password_hash(ADMIN_SALASANA_TIIVISTE, salasana)
      ):
        session["on_admin"] = True
        session["ilmoitus"] = "Kirjauduit sisään moderointiin."
      else:
        session["virhe"] = "Kirjautuminen epäonnistui."
      return redirect(url_for("admin_sivu"))

    if toiminto == "ulos":
      session.pop("on_admin", None)
      session["ilmoitus"] = "Kirjauduit ulos."
      return redirect(url_for("admin_sivu"))

    if not onko_admin():
      session["virhe"] = "Kirjaudu ensin."
      return redirect(url_for("admin_sivu"))

    if toiminto == "poista_kayttaja":
      kohde_uid = request.form.get("poistettava_uid", "").strip()
      kohde_nimi = normalisoi_tunnus(request.form.get("poistettava_tunnus", ""))
      kohde_avain = tunnus_avain(kohde_nimi)

      if not kohde_uid and not kohde_avain:
        session["virhe"] = "Anna poistettava käyttäjätunnus."
      else:
        kayttajat = lataa_kayttajat()
        poistetut_nimet = []
        poistetut_uidit = []

        for u_id, tiedot in list(kayttajat.items()):
          t_nimi = tiedot.get("nimi", "").strip()
          t_avain = tiedot.get("avain") or tunnus_avain(t_nimi)
          if (kohde_uid and u_id == kohde_uid) or (
              kohde_avain and t_avain == kohde_avain
          ):
            if t_nimi:
              poistetut_nimet.append(t_nimi)
            poistetut_uidit.append(u_id)
            del kayttajat[u_id]

        for u_id, tiedot in list(AKTIIVISET.items()):
          a_nimi = tiedot.get("nimi", "").strip()
          if (kohde_uid and u_id == kohde_uid) or (
              kohde_avain and tunnus_avain(a_nimi) == kohde_avain
          ):
            if a_nimi and a_nimi not in poistetut_nimet:
              poistetut_nimet.append(a_nimi)
            del AKTIIVISET[u_id]

        if poistetut_uidit or poistetut_nimet:
          tallenna_kayttajat(kayttajat)
          if session.get("uid") in poistetut_uidit or (
              kohde_avain
              and tunnus_avain(session.get("kayttaja", "")) == kohde_avain
          ):
            session.pop("kayttaja", None)
          nayttonimi = ", ".join(poistetut_nimet) or kohde_nimi or kohde_uid
          session["ilmoitus"] = f'Käyttäjätunnus "{nayttonimi}" poistettu.'
        else:
          session["virhe"] = "Käyttäjätunnusta ei löytynyt."

      return redirect(url_for("admin_sivu"))

    if toiminto == "vaihda_kayttajanimi":
      vanha_nimi = normalisoi_tunnus(request.form.get("vanha_nimi", ""))
      uusi_nimi = normalisoi_tunnus(request.form.get("uusi_nimi", ""))
      vanha_avain = tunnus_avain(vanha_nimi)
      uusi_avain = tunnus_avain(uusi_nimi)

      if not vanha_avain or len(uusi_nimi) < 2 or len(uusi_nimi) > 24:
        session["virhe"] = (
            "Anna nykyinen tunnus ja uusi tunnus (2–24 merkkiä)."
        )
      elif uusi_avain == tunnus_avain(ADMIN_KAYTTAJA) or uusi_avain in set(
          lataa_lukitut_tunnukset()
      ):
        session["virhe"] = "Uutta tunnusta ei voi käyttää."
      elif loytyyko_kielletty_sana(uusi_nimi):
        session["virhe"] = "Uusi tunnus sisältää kielletyn sanan."
      else:
        kayttajat = lataa_kayttajat()
        viestit = lataa_viestit()

        varattu = (
            any(
                t.get("avain") == uusi_avain and t.get("avain") != vanha_avain
                for t in kayttajat.values()
            )
            or any(
                t.get("nimi")
                and tunnus_avain(t["nimi"]) == uusi_avain
                and tunnus_avain(t["nimi"]) != vanha_avain
                for t in AKTIIVISET.values()
            )
            or any(
                tunnus_avain(v.get("kayttaja", "")) == uusi_avain
                and tunnus_avain(v.get("kayttaja", "")) != vanha_avain
                for v in viestit
            )
        )

        if varattu:
          session["virhe"] = (
              f'Käyttäjätunnus "{uusi_nimi}" on jo käytössä toisella.'
          )
        else:
          for tiedot in kayttajat.values():
            if tiedot.get("avain") == vanha_avain:
              tiedot["nimi"] = uusi_nimi
              tiedot["avain"] = uusi_avain
          tallenna_kayttajat(kayttajat)

          for v in viestit:
            if tunnus_avain(v.get("kayttaja", "")) == vanha_avain:
              v["kayttaja"] = uusi_nimi
          tallenna_viestit(viestit)

          for tiedot in AKTIIVISET.values():
            if tiedot.get("nimi") and tunnus_avain(tiedot["nimi"]) == vanha_avain:
              tiedot["nimi"] = uusi_nimi

          if tunnus_avain(session.get("kayttaja", "")) == vanha_avain:
            session["kayttaja"] = uusi_nimi

          session["ilmoitus"] = (
              f'Käyttäjätunnus vaihdettu: "{vanha_nimi}" -> "{uusi_nimi}".'
          )

      return redirect(url_for("admin_sivu"))

    if toiminto == "lukitse_tunnus_pois":
      kohde = normalisoi_tunnus(request.form.get("estetty_tunnus", ""))
      avain = tunnus_avain(kohde)
      if not avain or avain == tunnus_avain(ADMIN_KAYTTAJA):
        session["virhe"] = "Virheellinen tai suojaamaton tunnus."
      else:
        lukitut = lataa_lukitut_tunnukset()
        lukitut.append(avain)
        tallenna_lukitut_tunnukset(lukitut)
        session["ilmoitus"] = (
            f'Käyttäjätunnus "{kohde}" on lukittu pois käytöstä.'
        )
      return redirect(url_for("admin_sivu"))

    if toiminto == "avaa_tunnus":
      avain = tunnus_avain(request.form.get("avattava_avain", ""))
      lukitut = [x for x in lataa_lukitut_tunnukset() if x != avain]
      tallenna_lukitut_tunnukset(lukitut)
      session["ilmoitus"] = "Käyttäjätunnuksen lukitus poistettu."
      return redirect(url_for("admin_sivu"))

    if toiminto == "lisaa_kielletty_sana":
      sana = normalisoi_teksti(request.form.get("kielletty_sana", "")).strip()
      if len(sana) < 2 or len(sana) > 60:
        session["virhe"] = "Kielletyn sanan pituuden pitää olla 2–60 merkkiä."
      else:
        sanat = lataa_kielletyt_sanat()
        sanat.append(sana)
        tallenna_kielletyt_sanat(sanat)
        session["ilmoitus"] = f'Kielletty sana "{sana}" lisätty.'
      return redirect(url_for("admin_sivu"))

    if toiminto == "poista_kielletty_sana":
      kohde = request.form.get("poistettava_sana", "")
      sanat = [s for s in lataa_kielletyt_sanat() if s != kohde]
      tallenna_kielletyt_sanat(sanat)
      session["ilmoitus"] = "Kielletty sana poistettu."
      return redirect(url_for("admin_sivu"))

    if toiminto == "tallenna_muokkaus":
      viesti_id = request.form.get("viesti_id", "")
      uusi_teksti = request.form.get("uusi_teksti", "")
      if loytyyko_kielletty_sana(uusi_teksti):
        session["virhe"] = "Viesti sisältää kielletyn sanan."
      elif uusi_teksti.strip() and len(uusi_teksti) <= 2000:
        viestit = lataa_viestit()
        for v in viestit:
          if v["id"] == viesti_id:
            v["teksti"] = uusi_teksti
            v["aika"] = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
            v["muokattu"] = True
            break
        tallenna_viestit(viestit)
        session["ilmoitus"] = "Viestin sisältöä muokattu."
      return redirect(url_for("admin_sivu"))

    if toiminto == "poista":
      viesti_id = request.form.get("viesti_id", "")
      viestit = lataa_viestit()
      uudet = [v for v in viestit if v["id"] != viesti_id]
      tallenna_viestit(uudet)
      session["ilmoitus"] = "Viesti poistettu."
      return redirect(url_for("admin_sivu"))

    if toiminto == "tyhjenna_kaikki":
      tallenna_viestit([])
      session["ilmoitus"] = "Kaikki viestit poistettu."
      return redirect(url_for("admin_sivu"))

  virhe = session.pop("virhe", "")
  ilmoitus = session.pop("ilmoitus", "")
  muokattava_id = request.args.get("muokkaa", "")
  viestit = lataa_viestit()
  kayttajat = lataa_kayttajat()

  for v in viestit:
    v["nimi_vari"] = vari_kayttajalle(v.get("kayttaja", "Tuntematon"))

  return render_template(
      "admin.html",
      on_admin=onko_admin(),
      admin_kaytossa=ADMIN_SALASANA_TIIVISTE is not None,
      viestit=viestit,
      kayttajat=kayttajat,
      lukitut_tunnukset=lataa_lukitut_tunnukset(),
      kielletyt_sanat=lataa_kielletyt_sanat(),
      aktiiviset_lkm=len(AKTIIVISET),
      muokattava_id=muokattava_id,
      virhe=virhe,
      ilmoitus=ilmoitus,
  )


if __name__ == "__main__":
  app.run(host="0.0.0.0", port=5000, debug=False)
