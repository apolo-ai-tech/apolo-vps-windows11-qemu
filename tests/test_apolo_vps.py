#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Testes do Apolo VPS (unittest, somente stdlib).

Rodam sem QEMU instalado: validam a geração completa da VPS (arquivos,
XML, comandos QEMU, .rdp, senhas e validações). O boot real exige um
host com QEMU + swtpm + OVMF e a ISO oficial do Windows 11 — isso é
declarado com honestidade no README e no resultado-teste.txt.
"""

import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import apolo_vps as app  # noqa: E402


class TestUtilidades(unittest.TestCase):
    def test_parse_ram(self):
        self.assertEqual(app.parse_ram_mb("8G"), 8192)
        self.assertEqual(app.parse_ram_mb("8192M"), 8192)
        self.assertEqual(app.parse_ram_mb(4096), 4096)
        with self.assertRaises(ValueError):
            app.parse_ram_mb("muita")

    def test_parse_disco_2t(self):
        self.assertEqual(app.parse_disco_bytes("2T"), 2 * 1024**4)
        self.assertEqual(app.parse_disco_bytes("64G"), 64 * 1024**3)

    def test_senha_forte(self):
        for _ in range(20):
            senha = app.gerar_senha()
            self.assertTrue(app.senha_eh_forte(senha), senha)
            self.assertGreaterEqual(len(senha), 16)

    def test_hostfwd_local_so_loopback(self):
        regras = app.hostfwd("local", 3389)
        self.assertIn("hostfwd=tcp:127.0.0.1:3389-:3389", regras)
        self.assertIn("hostfwd=udp:127.0.0.1:3389-:3389", regras)

    def test_hostfwd_porta_customizada(self):
        regras = app.hostfwd("rede-local", 3390)
        self.assertIn("hostfwd=tcp::3390-:3389", regras)


class TestValidacao(unittest.TestCase):
    def test_rejeita_ram_menor_que_4g(self):
        with self.assertRaises(ValueError):
            app.montar_config(ram_mb=2048)

    def test_rejeita_disco_menor_que_64g(self):
        with self.assertRaises(ValueError):
            app.montar_config(disco="32G")

    def test_rejeita_porta_invalida(self):
        with self.assertRaises(ValueError):
            app.montar_config(porta_rdp=70000)

    def test_rejeita_rede_invalida(self):
        with self.assertRaises(ValueError):
            app.montar_config(rede="internet-aberta")

    def test_config_padrao(self):
        cfg = app.montar_config(ram_mb=8192)
        self.assertEqual(cfg["nome"], "VPS-WIN11")
        self.assertEqual(cfg["disco"], "2T")
        self.assertEqual(cfg["porta_rdp"], 3389)
        self.assertEqual(cfg["usuario"], "usuario")
        self.assertEqual(cfg["rede"], "local")
        self.assertTrue(app.senha_eh_forte(cfg["senha"]))


class TestGeracao(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pasta = Path(self.tmp.name) / "vps"
        self.cfg = app.montar_config(
            ram_mb=8192, vcpus=4, porta_rdp=3390,
            usuario="renata", rede="tailscale", host_endereco="100.64.0.10",
        )
        self.resultado = app.gerar(self.pasta, self.cfg, sem_disco=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_todos_os_arquivos_esperados(self):
        esperados = [
            "config.json", "autounattend.xml", "autounattend.iso",
            "pos-instalacao.ps1", "setupcomplete.cmd",
            "iniciar-vps.sh", "iniciar-vps-macos.sh",
            "iniciar-vps.ps1", "iniciar-vps.bat", "parar-vps.sh",
            "apolo-vps.service", "qemu-comando.txt",
            "VPS-WIN11.rdp", "CONEXAO-WINDOWS-APP.md",
            "CONEXAO-WINDOWS-APP.txt", "LEIA-ME-DA-VPS.txt",
        ]
        for nome in esperados:
            self.assertTrue((self.pasta / nome).exists(), f"faltou {nome}")
        self.assertFalse((self.pasta / "disco.qcow2").exists())  # --sem-disco

    def test_config_json(self):
        cfg = json.loads((self.pasta / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["disco"], "2T")
        self.assertEqual(cfg["porta_rdp"], 3390)
        self.assertEqual(cfg["host_endereco"], "100.64.0.10")
        self.assertTrue(app.senha_eh_forte(cfg["senha"]))

    def test_autounattend_xml_valido_e_completo(self):
        texto = (self.pasta / "autounattend.xml").read_text(encoding="utf-8")
        ET.fromstring(texto)  # parseia sem erro
        self.assertIn("Windows 11 Pro", texto)
        self.assertIn("pt-BR", texto)
        self.assertIn("renata", texto)
        self.assertIn("Administrators", texto)
        self.assertIn("pos-instalacao.ps1", texto)
        self.assertIn("VPS-WIN11", texto)  # nome do computador
        # Sem chave informada, não pode haver chave inventada
        self.assertNotIn("ProductKey", texto)

    def test_autounattend_com_chave_do_usuario(self):
        cfg = app.montar_config(chave_windows="XXXXX-XXXXX-XXXXX-XXXXX-XXXXX")
        texto = app.gerar_autounattend(cfg)
        ET.fromstring(texto)
        self.assertIn("XXXXX-XXXXX-XXXXX-XXXXX-XXXXX", texto)

    def test_iso_autounattend_estrutura(self):
        dados = (self.pasta / "autounattend.iso").read_bytes()
        self.assertEqual(len(dados) % 2048, 0)
        self.assertEqual(dados[16 * 2048 + 1:16 * 2048 + 6], b"CD001")
        self.assertEqual(dados[17 * 2048 + 1:17 * 2048 + 6], b"CD001")
        self.assertEqual(dados[17 * 2048 + 88:17 * 2048 + 91], b"%/@")  # Joliet
        self.assertIn("autounattend.xml".encode("utf-16-be"), dados)
        self.assertIn(b"Windows 11 Pro", dados)

    def test_comando_qemu(self):
        texto = (self.pasta / "qemu-comando.txt").read_text(encoding="utf-8")
        self.assertIn("qemu-img create -f qcow2 disco.qcow2 2T", texto)
        self.assertIn("tpm-tis", texto)
        self.assertIn("swtpm", texto)
        self.assertIn("OVMF", texto)
        self.assertIn("hostfwd=tcp:", texto)
        self.assertIn("3390-:3389", texto)
        self.assertIn("q35,smm=on", texto)
        self.assertIn("secure,value=on", texto)

    def test_args_qemu_por_sistema(self):
        linux = " ".join(app.build_qemu_args(self.cfg, "linux"))
        self.assertIn("accel=kvm:tcg", linux)
        self.assertIn("-cpu host", linux)
        mac = " ".join(app.build_qemu_args(self.cfg, "darwin"))
        self.assertIn("accel=hvf:tcg", mac)
        win = " ".join(app.build_qemu_args(self.cfg, "windows", instalar=True))
        self.assertIn("accel=whpx:tcg", win)
        self.assertIn("autounattend.iso", win)

    def test_rdp_pronto(self):
        rdp = (self.pasta / "VPS-WIN11.rdp").read_text(encoding="utf-8")
        self.assertIn("full address:s:100.64.0.10:3390", rdp)
        self.assertIn(r"username:s:.\renata", rdp)
        self.assertIn("enablecredsspsupport:i:1", rdp)  # NLA/CredSSP
        self.assertIn("redirectclipboard:i:1", rdp)

    def test_pos_instalacao_prepara_rdp(self):
        ps1 = (self.pasta / "pos-instalacao.ps1").read_text(encoding="utf-8")
        self.assertIn("fDenyTSConnections", ps1)
        self.assertIn("UserAuthentication", ps1)  # NLA
        self.assertIn("3389", ps1)
        self.assertIn("S-1-5-32-555", ps1)  # grupo Usuários da Área de Trabalho Remota
        self.assertIn("powercfg", ps1)
        self.assertIn("standby-timeout-ac 0", ps1)
        self.assertIn("VPS-PRONTA.txt", ps1)
        self.assertIn("qemu-ga-x86_64.msi", ps1)

    def test_scripts_de_inicializacao(self):
        sh = (self.pasta / "iniciar-vps.sh").read_text(encoding="utf-8")
        self.assertIn("swtpm socket --tpm2", sh)
        self.assertIn("OVMF_CODE", sh)
        self.assertIn("exec qemu-system-x86_64", sh)
        self.assertIn("fi\n", sh)  # script completo (regressão: truncamento)
        mac = (self.pasta / "iniciar-vps-macos.sh").read_text(encoding="utf-8")
        self.assertIn("hvf:tcg", mac)
        ps1 = (self.pasta / "iniciar-vps.ps1").read_text(encoding="utf-8")
        self.assertIn("whpx:tcg", ps1)
        bat = (self.pasta / "iniciar-vps.bat").read_text(encoding="utf-8")
        self.assertIn("iniciar-vps.ps1", bat)
        svc = (self.pasta / "apolo-vps.service").read_text(encoding="utf-8")
        self.assertIn("ExecStart=", svc)
        self.assertIn("parar-vps.sh", svc)
        self.assertIn("WantedBy=multi-user.target", svc)
        parar = (self.pasta / "parar-vps.sh").read_text(encoding="utf-8")
        self.assertIn("system_powerdown", parar)

    def test_guia_windows_app(self):
        md = (self.pasta / "CONEXAO-WINDOWS-APP.md").read_text(encoding="utf-8")
        self.assertIn("100.64.0.10:3390", md)
        self.assertIn("Conexão de PC", md)      # Android
        self.assertIn("Adicionar PC", md)       # macOS/Windows
        self.assertIn("Tailscale", md)
        self.assertIn("PIN", md)                # aviso: PIN não serve
        self.assertIn("Home", md)               # aviso da edição
        txt = (self.pasta / "CONEXAO-WINDOWS-APP.txt").read_text(encoding="utf-8")
        self.assertIn("Nome do PC", txt)

    def test_resultado_resumo(self):
        self.assertEqual(self.resultado["endereco_rdp"], "100.64.0.10:3390")
        self.assertEqual(self.resultado["usuario"], ".\\renata")
        self.assertFalse(self.resultado["disco_criado"])


class TestVerificarEStatus(unittest.TestCase):
    def test_verificar_nao_quebra_sem_qemu(self):
        checks = app.verificar()
        for chave in ("qemu-system-x86_64", "qemu-img", "swtpm", "ovmf",
                      "comando_instalacao", "pronto_para_boot"):
            self.assertIn(chave, checks)
        self.assertTrue(checks["pronto_para_gerar"])

    def test_status_e_parar_sem_vps_rodando(self):
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp) / "vps"
            app.gerar(pasta, app.montar_config(ram_mb=4096), sem_disco=True)
            st = app.status(pasta)
            self.assertFalse(st["rodando"])
            self.assertEqual(st["nome"], "VPS-WIN11")
            resultado = app.parar(pasta)
            self.assertTrue(resultado["parada"])

    def test_status_sem_config_erro_claro(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                app.status(Path(tmp))

    def test_cli_gerar_e_verificar(self):
        with tempfile.TemporaryDirectory() as tmp:
            pasta = str(Path(tmp) / "vps")
            codigo = app.main(["gerar", "--pasta", pasta, "--sem-disco", "--ram", "8G"])
            self.assertEqual(codigo, 0)
            self.assertTrue((Path(pasta) / "VPS-WIN11.rdp").exists())
            self.assertEqual(app.main(["verificar"]), 0)
            self.assertEqual(app.main(["status", "--pasta", pasta]), 0)

    def test_cli_rejeita_ram_baixa(self):
        with tempfile.TemporaryDirectory() as tmp:
            codigo = app.main(["gerar", "--pasta", str(Path(tmp) / "v"),
                               "--sem-disco", "--ram", "2G"])
            self.assertEqual(codigo, 2)


class TestBaixarWindows(unittest.TestCase):
    def test_extrai_product_edition_id(self):
        html = '<select><option value="">Escolha</option>' \
               '<option value="3813">Windows 11 (multi-edition ISO)</option></select>'
        self.assertEqual(app.extrair_product_edition_id(html), "3813")

    def test_extrai_sha256_da_pagina(self):
        h = "a" * 64
        html = f"<td>Brazilian Portuguese</td><td>64-bit</td><td>{h}</td>"
        self.assertEqual(app.extrair_sha256_pagina(html, "Brazilian Portuguese"), h)

    def test_seleciona_sku_ptbr_x64(self):
        dados = {"Skus": [
            {"Id": 1, "Language": "English", "LocalizedLanguage": "English",
             "FriendlyFileName": "Win11_English_x64.iso"},
            {"Id": 2, "Language": "Brazilian Portuguese",
             "LocalizedLanguage": "Português (Brasil)",
             "FriendlyFileName": "Win11_BrazilianPortuguese_x64.iso"},
        ]}
        self.assertEqual(app.selecionar_sku(dados, "Brazilian Portuguese"), "2")

    def test_seleciona_link_x64(self):
        dados = {"ProductDownloadOptions": [
            {"Uri": "https://software.download.prss.microsoft.com/x/Win11_arm64.iso",
             "DownloadType": 2},
            {"Uri": "https://software.download.prss.microsoft.com/x/Win11_x64.iso?t=1",
             "DownloadType": 1},
        ]}
        self.assertIn("x64", app.selecionar_link_x64(dados))

    def test_erros_da_microsoft_viram_erro_claro(self):
        dados = {"Errors": [{"Value": "SentinelReject"}]}
        with self.assertRaises(RuntimeError):
            app.selecionar_sku(dados, "Brazilian Portuguese")

    def test_resolver_link_fluxo_completo_sem_rede(self):
        chamadas = []

        def fake_get(url, referer=None, timeout=60):
            chamadas.append(url)
            if "software-download/windows11" in url:
                return ('<option value="3813">Windows 11</option>'
                        f'Brazilian Portuguese {"b" * 64}')
            if "vlscppe" in url:
                return ""
            if "mdt.js" in url:
                return 'x?w=ABC123&y rticks="123456"'
            if "ov-df.microsoft.com/?" in url:
                return ""
            if "getskuinformationbyproductedition" in url:
                return json.dumps({"Skus": [{"Id": 20046,
                                              "Language": "Brazilian Portuguese",
                                              "LocalizedLanguage": "Português (Brasil)",
                                              "FriendlyFileName": "Win11_x64.iso"}]})
            if "GetProductDownloadLinksBySku" in url:
                return json.dumps({"ProductDownloadOptions": [
                    {"Uri": "https://software.download.prss.microsoft.com/dbazure/"
                            "Windows11_x64_pt-br.iso?t=abc", "DownloadType": 1}]})
            raise AssertionError(url)

        original = app._ms_get
        app._ms_get = fake_get
        try:
            info = app.resolver_link_windows11("pt-BR")
        finally:
            app._ms_get = original
        self.assertEqual(info["sku"], "20046")
        self.assertEqual(info["nome_oficial"], "Windows11_x64_pt-br.iso")
        self.assertEqual(info["sha256"], "b" * 64)
        self.assertTrue(any("ov-df" in c for c in chamadas))


if __name__ == "__main__":
    unittest.main(verbosity=2)
