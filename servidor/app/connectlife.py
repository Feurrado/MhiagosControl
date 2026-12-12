"""Cliente da nuvem ConnectLife (Hisense).

Os aparelhos nao abrem porta na rede local: tudo passa pela nuvem. O login e o do app
atual: e-mail e senha no Gigya, o JWT dele vira um code no OAuth da Hisense e o code vira
access/refresh token. As chamadas vao para o gateway europeu, com a assinatura RSA dos
parametros. A senha so e usada na hora de entrar: o que fica guardado e o refresh token.

O refresh token GIRA a cada renovacao: quem guarda tem de gravar o novo sempre
(evento ao_mudar_token), senao a sessao cai na proxima renovacao.
"""

import base64
import hashlib
import json
import logging
import secrets
import threading
import time
import uuid

import httpx

CLIENT_ID = "5065059336212"
CLIENT_SECRET = "07swfKgvJhC3ydOUS9YV_SwVz0i4LKqlOLGNUukYHVMsJRF1b-iWeUGcNlXyYCeK"
RETORNO = "https://api.connectlife.io/swagger/oauth2-redirect.html"
URL_AUTORIZAR = "https://oauth.hijuconn.com/oauth/authorize"
URL_TOKEN = "https://oauth.hijuconn.com/oauth/token"
GIGYA_CHAVE = "4_yhTWQmHFpZkQZDSV1uV-_A"
URL_GIGYA_LOGIN = "https://accounts.eu1.gigya.com/accounts.login"
URL_GIGYA_JWT = "https://accounts.eu1.gigya.com/accounts.getJWT"
BASE = "https://clife-eu-gateway.hijuconn.com"
GATEWAY_APP_ID = "47110565134383"
GATEWAY_APP_SECRET = "yOzhz6junYno-nmULM3Wr7PU_dpSZN22ZdluvVWZ4uW5ZwwG8fIGCHTbrhcnU-iv"
GATEWAY_SUFIXO = "D9519A4B756946F081B7BB5B5E8D1197"
GATEWAY_VERSAO = "5.0"
GATEWAY_FUSO = "1.0"
GATEWAY_IDIOMA = "12"
GATEWAY_AGENTE = "connectlife/mhiagos"
GIGYA_ACEITE_PENDENTE = 206001

TOKEN_INVALIDO = 100026
RANDSTR_REPETIDO = 101005

# Chave publica do gateway (RSA 2048, SubjectPublicKeyInfo em base64).
_CHAVE_PUBLICA = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAyyWrNG6q475HIHu7sMVu"
    "vHof6vlgPeixmxa4EL/UsvVvHPz33NnWoQetQqit9TBNzUjMXw0KlY9PXM4iqHUU"
    "U+dSyNDq1jZWIiJ2C2FccppswJtIKL3NRMFvT9PFh6NlP/4FUcQKojgKFbF7Kacc"
    "JPKYHlwaO7qgoIjLxAHlSOXGpucJcOkPzT2EqsSVnW8sn8kenvNmghXDayhgxsh6"
    "AyxK4kehJplEnmX/iYCfNoFXknGcLqFWYccgBz3fybvx30C/0IgU1980L8QsUAv5"
    "esZmN8ugnbRgLRxKRlkQQLxQAiZMZdKTAx665YflT3YMHJvEFE8c2XFgoxHzSMc4"
    "BwIDAQAB"
)

log = logging.getLogger("connectlife")


class ConnectLifeErro(Exception):
    """Falha da nuvem. pede_login=True: o acesso nao vale mais."""

    def __init__(self, mensagem, pede_login=False):
        super().__init__(mensagem)
        self.pede_login = pede_login


def pede_login_no_token(status):
    """So 400 e 401 do endpoint de token dizem que o acesso acabou (invalid_grant).
    403, 408, 429 e o resto sao do caminho, nao da conta: tratar como "entre de novo"
    apagava o login por um soluco da nuvem."""
    return status in (400, 401)


def pede_login_na_api(status):
    """Na API, so o 401: um 403 tambem sai de proxy e de limite de taxa."""
    return status == 401


def novo_source_id():
    semente = uuid.uuid4().hex + str(time.time_ns())
    return "td001002000" + hashlib.md5(semente.encode()).hexdigest()


def _modulo_e_expoente():
    der = base64.b64decode(_CHAVE_PUBLICA)
    i = der.index(b"\x02\x82\x01\x01\x00") + 5
    n = int.from_bytes(der[i:i + 256], "big")
    return n, 65537


_N, _E = _modulo_e_expoente()


def rsa_cifrar(dados, n=None, e=None):
    """RSA com preenchimento PKCS#1 v1.5 (tipo 2), so a operacao publica, sem biblioteca."""
    n = n or _N
    e = e or _E
    k = (n.bit_length() + 7) // 8
    if len(dados) > k - 11:
        raise ValueError("dados grandes demais para a chave")
    enchimento = b""
    while len(enchimento) < k - 3 - len(dados):
        enchimento += bytes(b for b in secrets.token_bytes(k) if b)
    enchimento = enchimento[:k - 3 - len(dados)]
    m = int.from_bytes(b"\x00\x02" + enchimento + b"\x00" + dados, "big")
    return pow(m, e, n).to_bytes(k, "big")


def assinar_parametros(dados):
    """sign = RSA(SHA-256("k=v&..." em ordem de chave + sufixo)), em base64."""
    itens = []
    for k in sorted(k for k in dados if k != "sign"):
        v = dados[k]
        if isinstance(v, (dict, list)):
            v = json.dumps(v, separators=(",", ":"))
        itens.append("%s=%s" % (k, v))
    resumo = hashlib.sha256(("&".join(itens) + GATEWAY_SUFIXO).encode()).digest()
    return base64.b64encode(rsa_cifrar(resumo)).decode()


def _texto(v):
    if v is None:
        return None
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (int, float)):
        return str(v)
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


class ConnectLife:
    def __init__(self, refresh_token, source_id=None, ao_mudar_token=None, cliente=None):
        self.refresh_token = refresh_token
        self.source_id = source_id or novo_source_id()
        self.ao_mudar_token = ao_mudar_token
        self._access = None
        self._expira = 0.0
        self._trava = threading.Lock()
        # Uma renovacao por vez: o refresh token gira, e leitura e comando renovando
        # juntos mandariam o mesmo token duas vezes.
        self._renovando = threading.Lock()
        self._http = cliente or httpx.Client(timeout=20.0, headers={"User-Agent": "MhiagosCasa", "Accept": "application/json"})

    def fechar(self):
        try:
            self._http.close()
        except Exception:
            pass

    # ---------------- token ----------------

    def entrar_com_senha(self, email, senha):
        """E-mail e senha da ConnectLife: Gigya -> JWT -> code -> token. A senha nao fica guardada."""
        ident = self._gigya(URL_GIGYA_LOGIN, {"loginID": email, "password": senha, "APIKey": GIGYA_CHAVE})
        if ident.get("errorCode") or ident.get("errorMessage"):
            if ident.get("errorCode") == GIGYA_ACEITE_PENDENTE:
                raise ConnectLifeErro("Abra o app da ConnectLife e aceite os termos novos antes de entrar aqui.", True)
            log.warning("login recusado %s %s", ident.get("errorCode"), ident.get("errorMessage"))
            raise ConnectLifeErro("E-mail ou senha da ConnectLife nao conferem.", True)
        uid = _texto(ident.get("UID"))
        cookie = (ident.get("sessionInfo") or {}).get("cookieValue")
        if not uid or not cookie:
            raise ConnectLifeErro("A ConnectLife respondeu o login de um jeito estranho.", True)
        jwt = self._gigya(URL_GIGYA_JWT, {"APIKey": GIGYA_CHAVE, "login_token": cookie}).get("id_token")
        if not jwt:
            raise ConnectLifeErro("A ConnectLife nao entregou o token de entrada.", True)
        try:
            r = self._http.post(URL_AUTORIZAR, json={
                "client_id": CLIENT_ID, "redirect_uri": RETORNO, "idToken": jwt,
                "response_type": "code", "thirdType": "CDC", "thirdClientId": uid})
        except httpx.HTTPError as e:
            raise ConnectLifeErro("Sem resposta da ConnectLife: " + type(e).__name__) from e
        try:
            corpo = r.json()
        except ValueError:
            corpo = {}
        code = _texto(corpo.get("code")) if r.status_code == 200 else None
        if not code:
            log.warning("autorizacao recusada %s %s", r.status_code, r.text[:300])
            raise ConnectLifeErro("A ConnectLife recusou a autorizacao (%s)." % (
                _texto(corpo.get("error_description")) or r.status_code), True)
        self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": RETORNO,
                     "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET})

    def _gigya(self, url, campos):
        try:
            r = self._http.post(url, data=campos)
            return r.json() if r.status_code == 200 else {"errorCode": r.status_code, "errorMessage": r.text[:200]}
        except httpx.HTTPError as e:
            raise ConnectLifeErro("Sem resposta da ConnectLife: " + type(e).__name__) from e
        except ValueError:
            raise ConnectLifeErro("Resposta estranha da ConnectLife.") from None

    def _renovar(self):
        if not self.refresh_token:
            raise ConnectLifeErro("Sem acesso a ConnectLife: entre de novo.", True)
        self._token({"grant_type": "refresh_token", "refresh_token": self.refresh_token, "redirect_uri": RETORNO,
                     "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET})

    def _token(self, campos):
        try:
            r = self._http.post(URL_TOKEN, data=campos)
        except httpx.HTTPError as e:
            raise ConnectLifeErro("Sem resposta da ConnectLife: " + type(e).__name__) from e
        if r.status_code != 200:
            log.warning("token recusado %s %s", r.status_code, r.text[:300])
            if pede_login_no_token(r.status_code):
                raise ConnectLifeErro("A ConnectLife recusou o acesso: entre de novo.", True)
            raise ConnectLifeErro("Falha temporaria da ConnectLife.")
        o = r.json()
        access = _texto(o.get("access_token"))
        if not access:
            raise ConnectLifeErro("A ConnectLife recusou o acesso: entre de novo.", True)
        try:
            seg = int(o.get("expires_in") or 3600)
        except (TypeError, ValueError):
            seg = 3600
        if seg <= 0:
            seg = 3600
        with self._trava:
            self._access = access
            self._expira = time.time() + max(60, seg - 90)
            novo = _texto(o.get("refresh_token"))
            if novo:
                self.refresh_token = novo
        if self.ao_mudar_token:
            self.ao_mudar_token(self.refresh_token, self.source_id)

    def _valido(self):
        with self._trava:
            return self._access if self._access and time.time() < self._expira else None

    def _acesso(self):
        a = self._valido()
        if a:
            return a
        with self._renovando:
            a = self._valido()          # quem esperou na fila acha o acesso ja renovado
            if a:
                return a
            self._renovar()
        with self._trava:
            return self._access

    # ---------------- aparelhos ----------------

    def listar(self):
        r = self._chamar(BASE + "/clife-svc/pu/get_device_status_list", "GET")
        lista = r.get("deviceList")
        if not isinstance(lista, list):
            raise ConnectLifeErro("Resposta estranha da ConnectLife.")
        return [_aparelho(d) for d in lista if isinstance(d, dict) and "deviceId" in d]

    def propriedades(self, tipo, modelo):
        return self._chamar(BASE + "/clife-svc/get_property_list", "GET",
                            {"deviceTypeCode": tipo, "deviceFeatureCode": modelo})

    def autodiagnostico(self, puid):
        return self._chamar(BASE + "/basic/self_check/info", "POST", {"noRecord": "1", "puid": puid})

    def definir(self, puid, props):
        self._chamar(BASE + "/device/pu/property/set", "POST",
                     {"puid": puid, "properties": {k: str(v) for k, v in props.items()}})

    def _chamar(self, url, metodo, carga=None, repetir_token=True, repetir_rand=True):
        dados = {
            "accessToken": self._acesso(), "appId": GATEWAY_APP_ID, "appSecret": GATEWAY_APP_SECRET,
            "languageId": GATEWAY_IDIOMA, "randStr": secrets.token_hex(16),
            "timeStamp": str(int(time.time() * 1000)), "timezone": GATEWAY_FUSO, "version": GATEWAY_VERSAO,
        }
        dados.update(carga or {})
        dados["sign"] = assinar_parametros(dados)
        cab = {"User-Agent": GATEWAY_AGENTE}
        try:
            if metodo == "GET":
                r = self._http.get(url, params=dados, headers=cab)
            else:
                r = self._http.post(url, json=dados, headers=cab)
        except httpx.HTTPError as e:
            raise ConnectLifeErro("Sem resposta da ConnectLife: " + type(e).__name__) from e

        caminho = url.replace(BASE, "")
        if r.status_code != 200:
            log.warning("%s respondeu %s %s", caminho, r.status_code, r.text[:300])
            if pede_login_na_api(r.status_code):
                raise ConnectLifeErro("A sessao da ConnectLife expirou: entre de novo.", True)
            raise ConnectLifeErro("Falha temporaria da ConnectLife.")
        try:
            o = r.json().get("response")
        except (ValueError, AttributeError):
            o = None
        if not isinstance(o, dict):
            raise ConnectLifeErro("Resposta estranha da ConnectLife.")
        resultado = _texto(o.get("resultCode"))
        if resultado is None or resultado == "0":
            return o

        codigo_texto = _texto(o.get("errorCode")) or resultado
        try:
            codigo = int(codigo_texto)
        except ValueError:
            codigo = 0
        desc = _texto(o.get("errorDesc")) or _texto(o.get("msg")) or ""
        log.warning("%s erro %s %s", caminho, codigo_texto, desc)
        if codigo == TOKEN_INVALIDO and repetir_token:
            with self._trava:
                self._access = None
            return self._chamar(url, metodo, carga, False, repetir_rand)
        if codigo == RANDSTR_REPETIDO and repetir_rand:
            return self._chamar(url, metodo, carga, repetir_token, False)
        if codigo == TOKEN_INVALIDO:
            raise ConnectLifeErro("A sessao da ConnectLife expirou: entre de novo.", True)
        raise ConnectLifeErro("A ConnectLife respondeu erro %s %s" % (codigo_texto, desc))


def _aparelho(d):
    estado = {}
    st = d.get("statusList")
    if isinstance(st, dict):
        estado = {k: _texto(v) for k, v in st.items()}
    return {
        "puid": _texto(d.get("puid")) or "",
        "deviceId": _texto(d.get("deviceId")) or "",
        "apelido": _texto(d.get("deviceNickName")) or "",
        "tipo": _texto(d.get("deviceTypeCode")) or "",
        "tipoNome": _texto(d.get("deviceTypeName")) or "",
        "modelo": (_texto(d.get("deviceFeatureName")) or "").strip(),
        "codigoDoModelo": _texto(d.get("deviceFeatureCode")) or "",
        "comodo": _texto(d.get("roomName")) or "",
        # A nuvem usa offlineState == 1 para "conectado".
        "online": _texto(d.get("offlineState")) == "1",
        "estado": estado,
    }


def ar_condicionado(a):
    return a["tipo"] in ("009", "008")


def lavadora(a):
    return a["tipo"] in ("003", "025", "027", "004")
