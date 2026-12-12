"""Validacao de entrada, cabecalhos e login do servidor da Casa (revisao para producao)."""

import time
import unittest
from unittest import mock

from comum import AR, Base  # primeiro: prepara o ambiente

from app import casa, main, servico  # noqa: E402
from app import connectlife  # noqa: E402

META = {"t_power": {"grava": True, "valores": {}, "faixas": []},
        "t_temp": {"grava": True, "valores": {}, "faixas": [[16, 30]]},
        "t_trava": {"grava": False, "valores": {}, "faixas": []}}


class Cabecalhos(Base):
    def test_pagina_e_api_com_cabecalhos_de_protecao(self):
        for rota in ("/", "/api/saude"):
            r = self.cliente.get(rota)
            self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
            self.assertEqual(r.headers["x-frame-options"], "DENY")
            self.assertEqual(r.headers["x-content-type-options"], "nosniff")
            self.assertEqual(r.headers["referrer-policy"], "no-referrer")
        self.assertEqual(self.cliente.get("/api/saude").headers["cache-control"], "no-store")

    def test_marca_da_pagina(self):
        r = self.cliente.get("/")
        marca = self.cliente.get("/api/saude").json()["pagina"]
        self.assertRegex(marca, r"^[0-9a-f]{8}$")
        self.assertIn('<meta name="pagina" content="%s">' % marca, r.text)
        self.assertIn('<script src="/app.js?v=%s"></script>' % marca, r.text)
        self.assertEqual(r.headers["etag"], '"%s"' % marca)
        self.assertEqual(self.cliente.get("/", headers={"If-None-Match": r.headers["etag"]}).status_code, 304)

    def test_script_fora_da_pagina(self):
        r = self.cliente.get("/")
        csp = r.headers["content-security-policy"]
        self.assertIn("script-src 'self';", csp)
        self.assertNotIn("script-src 'self' 'unsafe-inline'", csp)
        self.assertEqual(r.text.count("<script"), 1, "so o script de arquivo; nada embutido")
        self.assertNotRegex(r.text, r"\son[a-z]+=", "sem tratador de evento embutido no HTML")
        js = self.cliente.get("/app.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("javascript", js.headers["content-type"])
        self.assertEqual(js.headers["cache-control"], "no-cache")
        self.assertIn('meta[name="pagina"]', js.text)

    def test_corpo_grande_demais(self):
        with mock.patch.object(main, "CORPO_MAXIMO", 100):
            r = self.cliente.post("/api/historico/importar", headers=self.cab, content=b"x" * 500)
        self.assertEqual(r.status_code, 413)

    def test_sem_documentacao_publica(self):
        self.assertEqual(self.cliente.get("/openapi.json").status_code, 404)


class Preferencias(Base):
    def _put(self, dados):
        return self.cliente.put("/api/preferencias", headers=self.cab, json={"dados": dados})

    def test_tipos_e_faixas(self):
        self.assertEqual(self._put({"tarifa": "abc"}).status_code, 422)
        self.assertEqual(self._put({"retornoTemp": 50}).status_code, 422)
        self.assertEqual(self._put({"alertaQuente": "sim"}).status_code, 422)
        self.assertEqual(self._put({"cenas": [{"nome": ""}]}).status_code, 422)
        self.assertEqual(self._put({"cenas": "x"}).status_code, 422)
        r = self._put({"tarifa": 0.9, "potenciaFrio": 1000.4, "desconhecida": 1})
        self.assertEqual(r.status_code, 200)
        d = r.json()["dados"]
        self.assertEqual(d["tarifa"], 0.9)
        self.assertEqual(d["potenciaFrio"], 1000)
        self.assertNotIn("desconhecida", d)

    def test_valor_ruim_nao_quebra_o_consumo(self):
        self._put({"tarifa": "abc"})
        self.assertEqual(self.cliente.get("/api/resumo-mes", headers=self.cab).status_code, 200)

    def test_cenas_validas_do_pc(self):
        cenas = [{"nome": "Noite", "icone": "lua", "desligar": False, "modo": -1, "temp": 24, "vento": -2,
                  "noturno": 1, "duracao": 60}]
        r = self._put({"cenas": cenas})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["dados"]["cenas"], cenas)


class Entradas(Base):
    def test_importar_rejeita_amostra_ou_ciclo_invalido(self):
        sem_t = {"amostras": [{"puid": "p-ar", "amb": 20}]}
        self.assertEqual(self.cliente.post("/api/historico/importar", headers=self.cab, json=sem_t).status_code, 422)
        ao_contrario = {"ciclos": [{"puid": "p-lav", "inicio": 1_800_000_100, "fim": 1_800_000_000}]}
        self.assertEqual(self.cliente.post("/api/historico/importar", headers=self.cab, json=ao_contrario).status_code, 422)
        puid_ruim = {"amostras": [{"puid": "a b<script>", "t": 1_800_000_000}]}
        self.assertEqual(self.cliente.post("/api/historico/importar", headers=self.cab, json=puid_ruim).status_code, 422)

    def test_agendamento_fora_da_faixa_ou_de_aparelho_desconhecido(self):
        agora = int(time.time())
        r = self.cliente.post("/api/agendamentos", headers=self.cab,
                              json={"puid": "p-ar", "quando": agora - 3600, "props": {"t_power": "0"}, "nome": "desligar"})
        self.assertEqual(r.status_code, 400)
        servico._aparelhos = [dict(AR, meta=META)]
        r = self.cliente.post("/api/agendamentos", headers=self.cab,
                              json={"puid": "outro", "quando": agora + 60, "props": {"t_power": "0"}, "nome": "desligar"})
        self.assertEqual(r.status_code, 404)
        r = self.cliente.post("/api/agendamentos", headers=self.cab,
                              json={"puid": "p-ar", "quando": agora + 60, "props": {"t power": "0"}, "nome": "desligar"})
        self.assertEqual(r.status_code, 400)
        r = self.cliente.post("/api/agendamentos", headers=self.cab,
                              json={"puid": "p-ar", "quando": agora + 60, "props": {"t_power": "0"}, "nome": "desligar"})
        self.assertEqual(r.status_code, 200)

    def test_comando_so_com_o_que_o_ar_grava(self):
        servico._aparelhos = [dict(AR, meta=META)]
        enviados = []
        with mock.patch.object(servico, "enviar", lambda puid, props, sem_bipe=False, origem="manual": enviados.append(props)):
            def post(props):
                return self.cliente.post("/api/aparelhos/p-ar/comando", headers=self.cab, json={"props": props})
            self.assertEqual(post({"t_trava": "1"}).status_code, 400)
            self.assertEqual(post({"t_power": "liga"}).status_code, 400)
            self.assertEqual(post({}).status_code, 400)
            self.assertEqual(self.cliente.post("/api/aparelhos/nao-existe/comando", headers=self.cab,
                                               json={"props": {"t_power": "1"}}).status_code, 404)
            self.assertEqual(post({"t_power": "1", "t_temp": "24"}).status_code, 200)
        self.assertEqual(enviados, [{"t_power": "1", "t_temp": "24"}])


class LoginComSenha(Base):
    def test_rota_chama_o_servico_com_e_mail_e_senha(self):
        entradas = []
        with mock.patch.object(servico, "entrar_com_senha", lambda e, s: entradas.append((e, s))):
            r = self.cliente.post("/api/conta/senha", headers=self.cab, json={"email": " a@b.com ", "senha": "x"})
            self.assertEqual(r.status_code, 200)
            r = self.cliente.post("/api/conta/senha", headers=self.cab, json={"email": "a@b.com"})
            self.assertEqual(r.status_code, 422)
            r = self.cliente.post("/api/conta/senha", json={"email": "a@b.com", "senha": "x"})
            self.assertEqual(r.status_code, 401)
        self.assertEqual(entradas, [("a@b.com", "x")])

    def _nuvem(self, gigya_ok=True, autoriza_ok=True):
        import httpx
        chamadas = []

        def resp(req):
            u = str(req.url)
            chamadas.append(u.split("?")[0])
            if "accounts.login" in u:
                if not gigya_ok:
                    return httpx.Response(200, json={"errorCode": 403042, "errorMessage": "invalid"})
                return httpx.Response(200, json={"UID": "U1", "sessionInfo": {"cookieValue": "COOKIE"}})
            if "getJWT" in u:
                return httpx.Response(200, json={"id_token": "JWT"})
            if u.endswith("/oauth/authorize"):
                return httpx.Response(200, json={"code": "COD"} if autoriza_ok else {"resultCode": 1, "error_description": "Invalid client"})
            if u.endswith("/oauth/token"):
                chamadas.append(req.content.decode())
                return httpx.Response(200, json={"access_token": "AT", "refresh_token": "RT", "expires_in": 3600})
            return httpx.Response(404)
        gravados = []
        n = connectlife.ConnectLife(None, None, lambda r, s: gravados.append(r),
                                    cliente=httpx.Client(transport=httpx.MockTransport(resp)))
        return n, chamadas, gravados

    def test_entrar_percorre_gigya_jwt_codigo_e_token(self):
        n, chamadas, gravados = self._nuvem()
        n.entrar_com_senha("a@b.com", "segredo")
        self.assertEqual(n.refresh_token, "RT")
        self.assertEqual(gravados, ["RT"])
        self.assertIn("grant_type=authorization_code", chamadas[-1])
        self.assertIn("code=COD", chamadas[-1])
        self.assertNotIn("segredo", " ".join(chamadas))

    def test_senha_errada_pede_login(self):
        n, _, gravados = self._nuvem(gigya_ok=False)
        with self.assertRaises(connectlife.ConnectLifeErro) as e:
            n.entrar_com_senha("a@b.com", "errada")
        self.assertTrue(e.exception.pede_login)
        self.assertEqual(gravados, [])

    def test_autorizacao_recusada_pede_login(self):
        n, _, _ = self._nuvem(autoriza_ok=False)
        with self.assertRaises(connectlife.ConnectLifeErro) as e:
            n.entrar_com_senha("a@b.com", "x")
        self.assertIn("Invalid client", str(e.exception))


class AssinaturaDoGateway(Base):
    def test_rsa_pkcs1_v15_desfaz_com_a_chave_privada(self):
        p, q, e = 2**127 - 1, 2**89 - 1, 65537
        n = p * q
        d = pow(e, -1, (p - 1) * (q - 1))
        k = (n.bit_length() + 7) // 8
        for _ in range(20):
            c = connectlife.rsa_cifrar(b"12345678", n, e)
            self.assertEqual(len(c), k)
            m = pow(int.from_bytes(c, "big"), d, n).to_bytes(k, "big")
            self.assertEqual(m[:2], b"\x00\x02")
            corpo = m[2:]
            i = corpo.index(b"\x00")
            self.assertGreaterEqual(i, 8)
            self.assertNotIn(b"\x00", corpo[:i])
            self.assertEqual(corpo[i + 1:], b"12345678")

    def test_chave_publica_do_gateway_tem_2048_bits(self):
        self.assertEqual(connectlife._N.bit_length(), 2048)
        self.assertEqual(len(connectlife.rsa_cifrar(b"x" * 32)), 256)

    def test_assina_chaves_em_ordem_sem_o_proprio_sign_e_json_compacto(self):
        import base64
        import hashlib
        visto = []
        with mock.patch.object(connectlife, "rsa_cifrar", lambda dados, *a: visto.append(dados) or dados):
            sig = connectlife.assinar_parametros({"b": "2", "a": "1", "sign": "x", "p": {"k": "v", "z": 1}})
        esperado = hashlib.sha256(('a=1&b=2&p={"k":"v","z":1}' + connectlife.GATEWAY_SUFIXO).encode()).digest()
        self.assertEqual(visto, [esperado])
        self.assertEqual(sig, base64.b64encode(esperado).decode())


IP_REAL = main.ip_do_cliente


class BloqueioDeChave(Base):
    def setUp(self):
        super().setUp()
        main._falhas.clear()
        # O cliente de teste nao tem IP real: usa o X-Forwarded-For como o proxy faria.
        p = mock.patch.object(main, "ip_do_cliente", lambda r: r.headers.get("x-forwarded-for", "?"))
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(main._falhas.clear)

    def _errar(self, n, ip="203.0.113.9"):
        return [self.cliente.get("/api/aparelhos", headers={"Authorization": "Bearer errada",
                                                            "X-Forwarded-For": ip}).status_code for _ in range(n)]

    def test_bloqueia_depois_de_varios_erros_e_nao_afeta_outro_ip(self):
        codigos = self._errar(main.FALHAS_MAX)
        self.assertEqual(set(codigos), {401})
        r = self.cliente.get("/api/aparelhos", headers={**self.cab, "X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(r.status_code, 429)   # nem a chave certa passa durante o bloqueio
        self.assertIn("retry-after", r.headers)
        r = self.cliente.get("/api/aparelhos", headers={**self.cab, "X-Forwarded-For": "198.51.100.7"})
        self.assertEqual(r.status_code, 200)

    def test_bloqueio_dobra_na_reincidencia_e_expira(self):
        self._errar(main.FALHAS_MAX)
        primeiro = main._bloqueado("203.0.113.9")
        self.assertGreater(primeiro, main.BLOQUEIO_BASE - 5)
        main._falhas["203.0.113.9"]["ate"] = 0   # expirou
        self._errar(main.FALHAS_MAX)
        self.assertGreater(main._bloqueado("203.0.113.9"), 2 * main.BLOQUEIO_BASE - 5)

    def test_saude_nunca_e_bloqueada(self):
        self._errar(main.FALHAS_MAX)
        self.assertEqual(self.cliente.get("/api/saude", headers={"X-Forwarded-For": "203.0.113.9"}).status_code, 200)

    def test_encaminhado_so_vale_de_par_privado(self):
        class Req:
            def __init__(self, par, xff):
                self.client = type("C", (), {"host": par})()
                self.headers = {"x-forwarded-for": xff}
        self.assertEqual(IP_REAL(Req("192.168.1.100", "1.2.3.4, 5.6.7.8")), "5.6.7.8")
        self.assertEqual(IP_REAL(Req("172.18.0.1", "5.6.7.8")), "5.6.7.8")
        self.assertEqual(IP_REAL(Req("8.8.8.8", "5.6.7.8")), "8.8.8.8")
        self.assertEqual(IP_REAL(Req("192.168.1.100", "lixo")), "192.168.1.100")

    def test_hsts_so_com_proxy_https(self):
        self.assertNotIn("strict-transport-security", self.cliente.get("/api/saude").headers)
        r = self.cliente.get("/api/saude", headers={"X-Forwarded-Proto": "https"})
        self.assertIn("max-age=", r.headers["strict-transport-security"])

    def test_corpo_comum_tem_limite_menor(self):
        r = self.cliente.put("/api/preferencias", headers=self.cab, content=b"x" * (main.CORPO_COMUM + 1))
        self.assertEqual(r.status_code, 413)


class ValidacaoDireta(unittest.TestCase):
    def test_preferencias_sem_objeto(self):
        with self.assertRaises(casa.PreferenciaInvalida):
            casa.validar_preferencias([1, 2])


if __name__ == "__main__":
    unittest.main()
