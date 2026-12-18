#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Apolo VPS — Windows 11 no QEMU
================================
Aplicativo (somente biblioteca padrão do Python 3) que gera uma VPS com
Windows 11 rodando no QEMU — disco virtual de 2 TB (qcow2 esparso),
TPM 2.0 emulado (swtpm) e UEFI com Secure Boot (OVMF) reais, sem
nenhum bypass — e produz TUDO o que o usuário precisa para conectar
pelo Windows App (Microsoft): arquivo .rdp pronto, campos preenchidos,
guia por plataforma, guia de acesso seguro via Tailscale/VPN e solução
de problemas.

Uso:
    python3 apolo_vps.py baixar-windows [--destino windows11.iso]
    python3 apolo_vps.py gerar [--pasta PASTA] [--iso CAMINHO] [...]
    python3 apolo_vps.py iniciar [--pasta PASTA] [--instalar]
    python3 apolo_vps.py parar   [--pasta PASTA] [--forcar]
    python3 apolo_vps.py status  [--pasta PASTA]
    python3 apolo_vps.py snapshot criar|listar|aplicar|apagar [NOME]
    python3 apolo_vps.py verificar
    python3 apolo_vps.py gui

Licença MIT. O Windows 11 é da Microsoft: use uma ISO oficial e uma
licença válida sua. Este aplicativo não ativa o Windows por você.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import string
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

APP_NOME = "Apolo VPS — Windows 11 no QEMU"
VERSAO = "1.1.0"
DISCO_PADRAO = "2T"
RAM_PADRAO_MB = 8192
RAM_MIN_MB = 4096
VCPU_PADRAO = 4
PORTA_RDP_PADRAO = 3389
USUARIO_PADRAO = "usuario"
NOME_PADRAO = "VPS-WIN11"
URL_WINDOWS11 = "https://www.microsoft.com/pt-br/software-download/windows11"
URL_VIRTIO_WIN = (
    "https://fedorapeople.org/groups/virt/virtio-win/"
    "direct-downloads/stable-virtio/virtio-win.iso"
)
URL_WINDOWS_APP = "https://learn.microsoft.com/pt-br/windows-app/get-started-connect-devices-desktops-apps"
URL_TAILSCALE = "https://tailscale.com/download"
REDES = ("local", "rede-local", "tailscale", "publico")

# Caminhos conhecidos do firmware OVMF (UEFI + Secure Boot) por sistema.
OVMF_CANDIDATOS = {
    "linux": [
        ("/usr/share/OVMF/OVMF_CODE_4M.secboot.fd", "/usr/share/OVMF/OVMF_VARS_4M.secboot.fd"),
        ("/usr/share/OVMF/OVMF_CODE_4M.ms.fd", "/usr/share/OVMF/OVMF_VARS_4M.ms.fd"),
        ("/usr/share/OVMF/OVMF_CODE.secboot.fd", "/usr/share/OVMF/OVMF_VARS.secboot.fd"),
        ("/usr/share/edk2/ovmf/OVMF_CODE.secboot.4m.fd", "/usr/share/edk2/ovmf/OVMF_VARS.4m.fd"),
        ("/usr/share/edk2/x64/OVMF_CODE.secboot.4m.fd", "/usr/share/edk2/x64/OVMF_VARS.4m.fd"),
        ("/usr/share/OVMF/OVMF_CODE.fd", "/usr/share/OVMF/OVMF_VARS.fd"),
    ],
    "darwin": [
        ("/opt/homebrew/share/qemu/edk2-x86_64-code.fd", "/opt/homebrew/share/qemu/edk2-i386-vars.fd"),
        ("/usr/local/share/qemu/edk2-x86_64-code.fd", "/usr/local/share/qemu/edk2-i386-vars.fd"),
    ],
    "windows": [
        (r"C:\Program Files\qemu\share\edk2-x86_64-code.fd", r"C:\Program Files\qemu\share\edk2-i386-vars.fd"),
    ],
}


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def sistema_atual() -> str:
    s = platform.system().lower()
    if s.startswith("win"):
        return "windows"
    if s == "darwin":
        return "darwin"
    return "linux"


def gerar_senha(tamanho: int = 20) -> str:
    """Senha forte: maiúsculas, minúsculas, dígitos e símbolos."""
    alfabeto = string.ascii_letters + string.digits + "!@#%*-_=+"
    while True:
        senha = "".join(secrets.choice(alfabeto) for _ in range(tamanho))
        if (
            any(c.islower() for c in senha)
            and any(c.isupper() for c in senha)
            and any(c.isdigit() for c in senha)
            and any(c in "!@#%*-_=+" for c in senha)
        ):
            return senha


def senha_eh_forte(senha: str) -> bool:
    return (
        len(senha) >= 14
        and any(c.islower() for c in senha)
        and any(c.isupper() for c in senha)
        and any(c.isdigit() for c in senha)
        and any(not c.isalnum() for c in senha)
    )


def parse_ram_mb(valor) -> int:
    """Aceita 8192, '8G', '8GB', '8192M'. Retorna MB."""
    if isinstance(valor, (int, float)):
        return int(valor)
    txt = str(valor).strip().upper().replace(" ", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(G|GB|M|MB)?", txt)
    if not m:
        raise ValueError(f"RAM inválida: {valor!r} (use ex.: 8G ou 8192M)")
    num = float(m.group(1))
    unidade = m.group(2) or "M"
    return int(num * 1024) if unidade.startswith("G") else int(num)


def parse_disco_bytes(valor: str) -> int:
    """Aceita '2T', '500G', '64G'. Retorna bytes (base 1024, como o qemu-img)."""
    txt = str(valor).strip().upper().replace(" ", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(T|TB|G|GB|M|MB)?", txt)
    if not m:
        raise ValueError(f"Tamanho de disco inválido: {valor!r} (use ex.: 2T)")
    num = float(m.group(1))
    unidade = (m.group(2) or "G")[0]
    mult = {"M": 1024**2, "G": 1024**3, "T": 1024**4}[unidade]
    return int(num * mult)


def ram_total_mb() -> int | None:
    try:
        if sistema_atual() == "linux":
            for linha in Path("/proc/meminfo").read_text().splitlines():
                if linha.startswith("MemTotal:"):
                    return int(linha.split()[1]) // 1024
        elif sistema_atual() == "darwin":
            out = subprocess.run(
                ["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5
            )
            return int(out.stdout.strip()) // (1024 * 1024)
        elif sistema_atual() == "windows":
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory"],
                capture_output=True, text=True, timeout=15,
            )
            return int(out.stdout.strip()) // (1024 * 1024)
    except Exception:
        return None
    return None


def ram_sugerida_mb() -> int:
    """Padrão 8 GB; se o host tiver pouca RAM, sugere o mínimo de 4 GB."""
    total = ram_total_mb()
    if total is None:
        return RAM_PADRAO_MB
    if total >= 16384:
        return RAM_PADRAO_MB
    if total >= 8192:
        return 6144
    return RAM_MIN_MB


def detectar_ip_rede_local() -> str | None:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


def detectar_ip_tailscale() -> str | None:
    exe = shutil.which("tailscale")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=5)
        ip = out.stdout.strip().splitlines()[0].strip()
        return ip or None
    except Exception:
        return None


def endereco_padrao(rede: str, informado: str | None) -> str:
    if informado:
        return informado
    if rede == "local":
        return "127.0.0.1"
    if rede == "tailscale":
        return detectar_ip_tailscale() or "SEU-IP-TAILSCALE"
    return detectar_ip_rede_local() or "IP-DO-HOST"


def hostfwd(rede: str, porta: int) -> list[str]:
    """Regras hostfwd do QEMU conforme o modo de rede escolhido."""
    if rede == "local":
        bind = "127.0.0.1"
    elif rede == "tailscale":
        bind = detectar_ip_tailscale() or "127.0.0.1"
    else:  # rede-local ou publico: escuta em todas as interfaces do host
        bind = ""
    return [
        f"hostfwd=tcp:{bind}:{porta}-:3389",
        f"hostfwd=udp:{bind}:{porta}-:3389",
    ]


def encontrar_ovmf(sistema: str | None = None) -> tuple[str, str] | None:
    sistema = sistema or sistema_atual()
    for code, vars_ in OVMF_CANDIDATOS.get(sistema, []):
        if Path(code).exists() and Path(vars_).exists():
            return code, vars_
    return None


def escrever(path: Path, conteudo: str, executavel: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(conteudo, encoding="utf-8", newline="\n")
    if executavel and os.name == "posix":
        path.chmod(0o755)
    return path


def proteger_arquivo(path: Path) -> None:
    """Restringe o arquivo (contém senha) ao dono, onde o SO permite."""
    if os.name == "posix":
        try:
            path.chmod(0o600)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Gerador de ISO 9660 + Joliet (somente stdlib)
# O Windows Setup procura "autounattend.xml" em mídia removível/CD.
# Joliet preserva os nomes longos (autounattend.xml, pos-instalacao.ps1).
# ---------------------------------------------------------------------------

def _be16(n: int) -> bytes:
    return n.to_bytes(2, "little") + n.to_bytes(2, "big")


def _be32(n: int) -> bytes:
    return n.to_bytes(4, "little") + n.to_bytes(4, "big")


def _data_dir(dt: datetime.datetime) -> bytes:
    return bytes([dt.year - 1900, dt.month, dt.day, dt.hour, dt.minute, dt.second, 0])


def _registro_dir(extent: int, tamanho: int, nome: bytes, diretorio: bool,
                  dt: datetime.datetime) -> bytes:
    rec = bytearray()
    rec.append(0)  # comprimento (preenchido no fim)
    rec.append(0)  # atributos estendidos
    rec += _be32(extent)
    rec += _be32(tamanho)
    rec += _data_dir(dt)
    rec.append(2 if diretorio else 0)
    rec.append(0)  # unidade
    rec.append(0)  # intervalo
    rec += _be16(1)  # número de sequência do volume
    rec.append(len(nome))
    rec += nome
    if len(nome) % 2 == 0:
        rec.append(0)  # preenchimento para comprimento par
    rec[0] = len(rec)
    return bytes(rec)


def _tabela_caminhos(extent_raiz: int, big_endian: bool) -> bytes:
    ordem = "big" if big_endian else "little"
    rec = bytes([1, 0]) + extent_raiz.to_bytes(4, ordem) + (1).to_bytes(2, ordem) + b"\x00\x00"
    return rec.ljust(2048, b"\x00")


def _volume_descriptor(tipo: int, extent_raiz: int, total_setores: int,
                       l_path: int, m_path: int, joliet: bool,
                       dt: datetime.datetime) -> bytes:
    vd = bytearray(2048)
    vd[0] = tipo
    vd[1:6] = b"CD001"
    vd[6] = 1
    if joliet:
        vd[88:91] = b"%/@"  # sequência de escape Joliet (UCS-2 nível 3)
    texto = (lambda s: s.encode("utf-16-be") if joliet else s.encode("ascii"))

    def campo(inicio: int, tamanho: int, valor: str):
        bruto = texto(valor)
        if joliet:
            bruto = bruto[:tamanho]
            faltam = tamanho - len(bruto)
            bruto = bruto + b"\x00\x20" * (faltam // 2) + (b"\x00" if faltam % 2 else b"")
            vd[inicio:inicio + tamanho] = bruto
        else:
            vd[inicio:inicio + tamanho] = bruto[:tamanho].ljust(tamanho, b" ")

    campo(40, 32, "APOLO_VPS_WIN11")
    vd[80:88] = _be32(total_setores)
    vd[120:124] = _be16(1)
    vd[124:128] = _be16(1)
    vd[128:132] = _be16(2048)
    vd[132:140] = _be32(10)  # tamanho da tabela de caminhos (só a raiz)
    vd[140:144] = l_path.to_bytes(4, "little")
    vd[148:152] = m_path.to_bytes(4, "big")
    vd[156:190] = _registro_dir(extent_raiz, 2048, b"\x00", True, dt)
    carimbo = dt.strftime("%Y%m%d%H%M%S00").encode("ascii") + b"\x00"
    for ini in (813, 830, 847, 864):
        vd[ini:ini + 17] = carimbo
    vd[881] = 1  # versão da estrutura de arquivos
    return bytes(vd)


_NOMES_ISO = {
    "autounattend.xml": "AUTOUNAT.XML;1",
    "pos-instalacao.ps1": "POSINSTA.PS1;1",
    "setupcomplete.cmd": "SETUPCOM.CMD;1",
}


def criar_iso_autounattend(destino: Path, arquivos: dict[str, bytes]) -> Path:
    """Cria uma ISO 9660/Joliet com os arquivos na raiz (1 nível)."""
    dt = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    nomes = sorted(arquivos.keys())

    # Layout: 16 PVD, 17 SVD(Joliet), 18 terminador, 19-22 tabelas,
    # 23 diretório primário, 24 diretório Joliet, 25+ dados dos arquivos.
    ext_l_p, ext_m_p, ext_l_j, ext_m_j = 19, 20, 21, 22
    ext_dir_p, ext_dir_j = 23, 24
    proximo = 25
    extents: dict[str, tuple[int, int]] = {}
    for nome in nomes:
        tamanho = len(arquivos[nome])
        extents[nome] = (proximo, tamanho)
        proximo += max(1, (tamanho + 2047) // 2048)
    total = proximo

    def diretorio(joliet: bool, proprio: int) -> bytes:
        recs = [
            _registro_dir(proprio, 2048, b"\x00", True, dt),
            _registro_dir(proprio, 2048, b"\x01", True, dt),
        ]
        for nome in nomes:
            ext, tam = extents[nome]
            if joliet:
                nome_b = nome.encode("utf-16-be")
            else:
                nome_b = _NOMES_ISO.get(nome, nome.upper()[:12]).encode("ascii")
            recs.append(_registro_dir(ext, tam, nome_b, False, dt))
        return b"".join(recs).ljust(2048, b"\x00")

    terminador = bytearray(2048)
    terminador[0] = 255
    terminador[1:6] = b"CD001"
    terminador[6] = 1

    setores: list[bytes] = [b"\x00" * 2048] * 16
    setores.append(_volume_descriptor(1, ext_dir_p, total, ext_l_p, ext_m_p, False, dt))
    setores.append(_volume_descriptor(2, ext_dir_j, total, ext_l_j, ext_m_j, True, dt))
    setores.append(bytes(terminador))
    setores.append(_tabela_caminhos(ext_dir_p, False))
    setores.append(_tabela_caminhos(ext_dir_p, True))
    setores.append(_tabela_caminhos(ext_dir_j, False))
    setores.append(_tabela_caminhos(ext_dir_j, True))
    setores.append(diretorio(False, ext_dir_p))
    setores.append(diretorio(True, ext_dir_j))
    for nome in nomes:
        dados = arquivos[nome]
        setores.append(dados.ljust(max(1, (len(dados) + 2047) // 2048) * 2048, b"\x00"))

    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(b"".join(setores))
    return destino


# ---------------------------------------------------------------------------
# autounattend.xml — instalação automática do Windows 11 Pro (pt-BR)
# ---------------------------------------------------------------------------

def _el(pai, tag, texto=None, **attrs):
    filho = ET.SubElement(pai, tag, attrs)
    if texto is not None:
        filho.text = str(texto)
    return filho


def _componente(pai, nome, **extra):
    attrs = {
        "name": nome,
        "processorArchitecture": "amd64",
        "publicKeyToken": "31bf3856ad364e35",
        "language": "neutral",
        "versionScope": "nonSxS",
    }
    attrs.update(extra)
    return ET.SubElement(pai, "component", attrs)


def gerar_autounattend(cfg: dict) -> str:
    """Gera o autounattend.xml válido (Windows 11 Pro, pt-BR, conta local).

    Sem nenhum bypass: TPM 2.0 e Secure Boot são reais (swtpm + OVMF).
    A chave de produto é opcional — se o usuário não informar a dele,
    o Windows instala e pede ativação depois, como a Microsoft prevê.
    """
    ET.register_namespace("", "urn:schemas-microsoft-com:unattend")
    ET.register_namespace("wcm", "http://schemas.microsoft.com/WMIConfig/2002/State")
    raiz = ET.Element("{urn:schemas-microsoft-com:unattend}unattend")

    # ---- windowsPE: idioma, drivers virtio, disco, edição Pro ----
    pe = _el(raiz, "settings", None, **{"pass": "windowsPE"})

    intl = _componente(pe, "Microsoft-Windows-International-Core-WinPE")
    _el(intl, "SetupUILanguage")
    _el(intl.find("SetupUILanguage"), "UILanguage", "pt-BR")
    _el(intl, "InputLocale", "0416:00010416")  # pt-BR ABNT2
    _el(intl, "SystemLocale", "pt-BR")
    _el(intl, "UILanguage", "pt-BR")
    _el(intl, "UserLocale", "pt-BR")

    pnp = _componente(pe, "Microsoft-Windows-PnpCustomizationsWinPE")
    caminhos = _el(pnp, "DriverPaths")
    ordem = 1
    for letra in "DEFGH":
        for pasta in ("vioscsi", "viostor", "NetKVM"):
            pc = _el(caminhos, "PathAndCredentials", None,
                     **{"{http://schemas.microsoft.com/WMIConfig/2002/State}action": "add",
                        "{http://schemas.microsoft.com/WMIConfig/2002/State}keyValue": str(ordem)})
            _el(pc, "Path", f"{letra}:\\{pasta}\\w11\\amd64")
            ordem += 1

    setup = _componente(pe, "Microsoft-Windows-Setup")
    disco = _el(setup, "DiskConfiguration")
    d0 = _el(disco, "Disk", None,
             **{"{http://schemas.microsoft.com/WMIConfig/2002/State}action": "add"})
    _el(d0, "DiskID", 0)
    _el(d0, "WillWipeDisk", "true")
    partes = _el(d0, "CreatePartitions")
    for tam, tipo in ((300, "EFI"), (16, "MSR"), (None, "Primary")):
        cp = _el(partes, "CreatePartition", None,
                 **{"{http://schemas.microsoft.com/WMIConfig/2002/State}action": "add"})
        _el(cp, "Order", len(partes))
        _el(cp, "Type", tipo)
        if tam is None:
            _el(cp, "Extend", "true")
        else:
            _el(cp, "Size", tam)
    mods = _el(d0, "ModifyPartitions")
    m1 = _el(mods, "ModifyPartition", None,
             **{"{http://schemas.microsoft.com/WMIConfig/2002/State}action": "add"})
    _el(m1, "Order", 1); _el(m1, "PartitionID", 1)
    _el(m1, "Format", "FAT32"); _el(m1, "Label", "EFI")
    m3 = _el(mods, "ModifyPartition", None,
             **{"{http://schemas.microsoft.com/WMIConfig/2002/State}action": "add"})
    _el(m3, "Order", 2); _el(m3, "PartitionID", 3)
    _el(m3, "Format", "NTFS"); _el(m3, "Label", "Windows"); _el(m3, "Letter", "C")

    img = _el(setup, "ImageInstall")
    osimg = _el(img, "OSImage")
    instala_em = _el(osimg, "InstallTo")
    _el(instala_em, "DiskID", 0)
    _el(instala_em, "PartitionID", 3)
    _el(osimg, "WillShowUI", "OnError")
    origem = _el(osimg, "InstallFrom")
    meta = _el(origem, "MetaData", None,
               **{"{http://schemas.microsoft.com/WMIConfig/2002/State}action": "add"})
    _el(meta, "Key", "/IMAGE/NAME")
    _el(meta, "Value", "Windows 11 Pro")

    dados = _el(setup, "UserData")
    _el(dados, "AcceptEula", "true")
    _el(dados, "FullName", cfg["usuario"])
    _el(dados, "Organization", "Apolo VPS")
    if cfg.get("chave_windows"):
        chave = _el(dados, "ProductKey")
        _el(chave, "Key", cfg["chave_windows"])
        _el(chave, "WillShowUI", "Never")

    # ---- specialize: nome do computador e fuso ----
    spec = _el(raiz, "settings", None, **{"pass": "specialize"})
    shell = _componente(spec, "Microsoft-Windows-Shell-Setup")
    _el(shell, "ComputerName", cfg["nome"])
    _el(shell, "TimeZone", "E. South America Standard Time")

    # ---- oobeSystem: conta local administradora + pós-instalação ----
    oobe_pass = _el(raiz, "settings", None, **{"pass": "oobeSystem"})
    shell2 = _componente(oobe_pass, "Microsoft-Windows-Shell-Setup")
    intl2 = _componente(oobe_pass, "Microsoft-Windows-International-Core")
    _el(intl2, "InputLocale", "0416:00010416")
    _el(intl2, "SystemLocale", "pt-BR")
    _el(intl2, "UILanguage", "pt-BR")
    _el(intl2, "UserLocale", "pt-BR")

    oobe = _el(shell2, "OOBE")
    _el(oobe, "HideEULAPage", "true")
    _el(oobe, "HideLocalAccountScreen", "true")
    _el(oobe, "HideOnlineAccountScreens", "true")
    _el(oobe, "HideWirelessSetupInOOBE", "true")
    _el(oobe, "ProtectYourPC", 3)

    contas = _el(shell2, "UserAccounts")
    locais = _el(contas, "LocalAccounts")
    conta = _el(locais, "LocalAccount", None,
                **{"{http://schemas.microsoft.com/WMIConfig/2002/State}action": "add"})
    senha_el = _el(conta, "Password")
    _el(senha_el, "Value", cfg["senha"])
    _el(senha_el, "PlainText", "true")
    _el(conta, "DisplayName", cfg["usuario"])
    _el(conta, "Group", "Administrators")
    _el(conta, "Name", cfg["usuario"])

    auto = _el(shell2, "AutoLogon")
    senha_auto = _el(auto, "Password")
    _el(senha_auto, "Value", cfg["senha"])
    _el(senha_auto, "PlainText", "true")
    _el(auto, "Enabled", "true")
    _el(auto, "LogonCount", 1)
    _el(auto, "Username", cfg["usuario"])

    comandos = _el(shell2, "FirstLogonCommands")
    cmd1 = _el(comandos, "SynchronousCommand", None,
               **{"{http://schemas.microsoft.com/WMIConfig/2002/State}action": "add"})
    _el(cmd1, "Order", 1)
    _el(cmd1, "Description", "Apolo VPS: prepara o Windows para o Windows App (RDP)")
    _el(cmd1, "CommandLine",
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -Command '
        '"$f = Get-PSDrive -PSProvider FileSystem | ForEach-Object { '
        'Join-Path $_.Root \'pos-instalacao.ps1\' } | Where-Object { Test-Path $_ } '
        '| Select-Object -First 1; if ($f) { & $f }"')
    _el(cmd1, "RequiresUserInput", "false")

    ET.indent(raiz, space="  ")
    corpo = ET.tostring(raiz, encoding="unicode", xml_declaration=False)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + corpo + "\n"


# ---------------------------------------------------------------------------
# Pós-instalação dentro do Windows (guest)
# ---------------------------------------------------------------------------

def gerar_pos_instalacao(cfg: dict) -> str:
    usuario = cfg["usuario"]
    nome = cfg["nome"]
    return f'''# pos-instalacao.ps1 — Apolo VPS: deixa o Windows 11 pronto para o Windows App
# Executado automaticamente no primeiro logon (autounattend.xml).
# Pode ser executado de novo manualmente como Administrador, sem problema.
$ErrorActionPreference = "Continue"
$Pasta = "C:\\ApoloVPS"
New-Item -ItemType Directory -Force -Path $Pasta | Out-Null
Start-Transcript -Path "$Pasta\\pos-instalacao.log" -Append | Out-Null
Write-Host "=== Apolo VPS: pos-instalacao iniciada ==="

# 1) Ativa a Area de Trabalho Remota (o Windows App conecta via RDP)
Set-ItemProperty -Path "HKLM:\\System\\CurrentControlSet\\Control\\Terminal Server" `
    -Name "fDenyTSConnections" -Value 0 -Type DWord -Force
# Mantem a Autenticacao em Nivel de Rede (NLA) — mais seguro
Set-ItemProperty -Path "HKLM:\\System\\CurrentControlSet\\Control\\Terminal Server\\WinStations\\RDP-Tcp" `
    -Name "UserAuthentication" -Value 1 -Type DWord -Force
Set-Service -Name TermService -StartupType Automatic
Start-Service -Name TermService -ErrorAction SilentlyContinue

# 2) Firewall: libera o RDP (TCP 3389 e UDP 3389)
try {{ Enable-NetFirewallRule -Name "RemoteDesktop*" -ErrorAction Stop }} catch {{ }}
foreach ($proto in @("TCP", "UDP")) {{
    $regra = "ApoloVPS-RDP-$proto"
    if (-not (Get-NetFirewallRule -Name $regra -ErrorAction SilentlyContinue)) {{
        New-NetFirewallRule -Name $regra -DisplayName "Apolo VPS RDP $proto" `
            -Direction Inbound -Protocol $proto -LocalPort 3389 -Action Allow `
            -Profile Private,Domain | Out-Null
    }}
}}

# 3) Garante o usuario no grupo Usuarios da Area de Trabalho Remota (SID fixo)
try {{
    $grupo = Get-LocalGroup -SID "S-1-5-32-555"
    Add-LocalGroupMember -Group $grupo -Member "{usuario}" -ErrorAction SilentlyContinue
}} catch {{ Write-Host "Aviso: nao foi possivel ajustar o grupo RDP: $_" }}

# 4) Energia: o PC nunca dorme (o Windows App nao conecta em PC dormindo)
powercfg /change standby-timeout-ac 0
powercfg /change standby-timeout-dc 0
powercfg /change hibernate-timeout-ac 0
powercfg /change hibernate-timeout-dc 0
powercfg /change monitor-timeout-ac 0
powercfg /hibernate off

# 5) Rede privada + descoberta de rede (facilita achar o PC pelo nome)
try {{
    Get-NetConnectionProfile | Set-NetConnectionProfile -NetworkCategory Private
}} catch {{ }}
foreach ($g in @("Network Discovery", "Descoberta de Rede")) {{
    netsh advfirewall firewall set rule group="$g" new enable=Yes 2>$null | Out-Null
}}

# 6) Drivers virtio + QEMU Guest Agent (se a ISO virtio-win estiver anexada)
$unidades = Get-PSDrive -PSProvider FileSystem | Select-Object -ExpandProperty Root
foreach ($u in $unidades) {{
    foreach ($inst in @("virtio-win-gt-x64.msi", "virtio-win-guest-tools.exe")) {{
        $caminho = Join-Path $u $inst
        if (Test-Path $caminho) {{
            Write-Host "Instalando drivers virtio: $caminho"
            if ($caminho -like "*.msi") {{
                Start-Process msiexec.exe -ArgumentList "/i `"$caminho`" /qn /norestart" -Wait
            }} else {{
                Start-Process $caminho -ArgumentList "/S" -Wait
            }}
        }}
    }}
    $agente = Join-Path $u "guest-agent\\qemu-ga-x86_64.msi"
    if (Test-Path $agente) {{
        Write-Host "Instalando QEMU Guest Agent: $agente"
        Start-Process msiexec.exe -ArgumentList "/i `"$agente`" /qn /norestart" -Wait
    }}
    foreach ($pastaDrv in @("vioscsi\\w11\\amd64", "viostor\\w11\\amd64", "NetKVM\\w11\\amd64", "Balloon\\w11\\amd64")) {{
        $inf = Join-Path $u $pastaDrv
        if (Test-Path $inf) {{
            pnputil /add-driver "$inf\\*.inf" /subdirs /install 2>$null | Out-Null
        }}
    }}
}}

# 7) Seguranca: desliga o logon automatico usado so na instalacao
Set-ItemProperty -Path "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon" `
    -Name "AutoAdminLogon" -Value "0" -Force
Remove-ItemProperty -Path "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon" `
    -Name "DefaultPassword" -ErrorAction SilentlyContinue

# 8) Arquivo de boas-vindas com os dados de conexao (sem a senha)
$ips = (Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object {{ $_.IPAddress -notlike "169.254*" }} |
    Select-Object -ExpandProperty IPAddress) -join ", "
@"
============================================================
  {nome} — sua VPS Windows 11 esta pronta!
============================================================
Computador (nome): {nome}
Usuario:           {usuario}
Senha:             a senha gerada pelo Apolo VPS (esta no
                   arquivo config.json na pasta da VPS, no host)
Area de Trabalho Remota: ATIVADA (porta 3389 dentro da VPS)
IPs internos da VPS: $ips

Para conectar: abra o Windows App no celular/PC e adicione
um PC com o endereco que o Apolo VPS mostrou no host
(arquivo CONEXAO-WINDOWS-APP.txt na pasta da VPS).
============================================================
"@ | Out-File -FilePath "C:\\VPS-PRONTA.txt" -Encoding utf8

Write-Host "=== Apolo VPS: pos-instalacao concluida. Veja C:\\VPS-PRONTA.txt ==="
Stop-Transcript | Out-Null
'''


def gerar_setupcomplete() -> str:
    return (
        "@echo off\r\n"
        "REM setupcomplete.cmd — Apolo VPS (uso manual / reexecucao)\r\n"
        "REM A pos-instalacao roda sozinha no primeiro logon; este arquivo\r\n"
        "REM serve para rodar de novo, se precisar.\r\n"
        "powershell.exe -NoProfile -ExecutionPolicy Bypass -File \"%~dp0pos-instalacao.ps1\"\r\n"
    )


# ---------------------------------------------------------------------------
# Comando QEMU e scripts de inicialização
# ---------------------------------------------------------------------------

def build_qemu_args(cfg: dict, sistema: str, instalar: bool = False,
                    pasta: str = ".") -> list[str]:
    """Argumentos do QEMU para a VPS (TPM 2.0 + Secure Boot reais)."""
    accel = {"linux": "kvm:tcg", "darwin": "hvf:tcg", "windows": "whpx:tcg"}[sistema]
    cpu = "qemu64" if sistema == "windows" else "host"
    netdev = "user,id=net0," + ",".join(hostfwd(cfg["rede"], int(cfg["porta_rdp"])))
    args = [
        "qemu-system-x86_64",
        "-name", cfg["nome"],
        "-machine", f"q35,smm=on,accel={accel}",
        "-cpu", cpu,
        "-m", str(cfg["ram_mb"]),
        "-smp", str(cfg["vcpus"]),
        "-global", "driver=cfi.pflash01,property=secure,value=on",
        "-drive", "if=pflash,format=raw,readonly=on,file=OVMF_CODE.secboot.fd",
        "-drive", f"if=pflash,format=raw,file={pasta}/OVMF_VARS.fd",
        "-chardev", f"socket,id=chrtpm,path={pasta}/tpm/swtpm-sock",
        "-tpmdev", "emulator,id=tpm0,chardev=chrtpm",
        "-device", "tpm-tis,tpmdev=tpm0",
        "-device", "virtio-scsi-pci,id=scsi0",
        "-drive", f"file={pasta}/disco.qcow2,format=qcow2,if=none,id=disk0,cache=writeback,discard=unmap",
        "-device", "scsi-hd,drive=disk0,bus=scsi0.0",
        "-netdev", netdev,
        "-device", "virtio-net-pci,netdev=net0",
        "-device", "qemu-xhci",
        "-device", "usb-tablet",
        "-vga", "qxl",
        "-spice", "port=5930,addr=127.0.0.1,disable-ticketing=on",
        "-pidfile", f"{pasta}/qemu.pid",
    ]
    if sistema == "windows":
        args += ["-qmp", "tcp:127.0.0.1:4444,server,nowait"]
    else:
        args += ["-qmp", f"unix:{pasta}/qmp.sock,server,nowait"]
    if instalar:
        args += [
            "-drive", f"file={cfg.get('iso') or 'windows11.iso'},media=cdrom,if=ide,index=0",
            "-drive", f"file={pasta}/autounattend.iso,media=cdrom,if=ide,index=1",
        ]
        if cfg.get("virtio_iso"):
            args += ["-drive", f"file={cfg['virtio_iso']},media=cdrom,if=ide,index=2"]
        args += ["-boot", "order=d,menu=on", "-display", "default"]
    else:
        args += ["-boot", "order=c,menu=on", "-display", "none"]
    return args


def gerar_qemu_comando_txt(cfg: dict) -> str:
    linhas = [
        f"# Comandos QEMU da {cfg['nome']} (gerados pelo Apolo VPS)",
        "",
        "# 1) Criar o disco de 2 TB (qcow2 esparso — cresce conforme o uso):",
        f"qemu-img create -f qcow2 disco.qcow2 {cfg['disco']}",
        "",
        "# 2) TPM 2.0 emulado (swtpm):",
        "swtpm socket --tpm2 --tpmstate dir=./tpm --ctrl type=unixio,path=./tpm/swtpm-sock --daemon",
        "",
        "# 3) Iniciar a VPS (use iniciar-vps.sh, que detecta os caminhos do OVMF):",
        " ".join(build_qemu_args(cfg, "linux")),
        "",
        "# 4) Primeira instalação (com as ISOs anexadas):",
        " ".join(build_qemu_args(cfg, "linux", instalar=True)),
    ]
    return "\n".join(linhas) + "\n"


def gerar_iniciar_sh(cfg: dict, macos: bool = False) -> str:
    porta = cfg["porta_rdp"]
    if macos:
        ovmf_bloco = '''OVMF_CODE="/opt/homebrew/share/qemu/edk2-x86_64-code.fd"
OVMF_VARS_SRC="/opt/homebrew/share/qemu/edk2-i386-vars.fd"
[ -f "$OVMF_CODE" ] || OVMF_CODE="/usr/local/share/qemu/edk2-x86_64-code.fd"
[ -f "$OVMF_VARS_SRC" ] || OVMF_VARS_SRC="/usr/local/share/qemu/edk2-i386-vars.fd"
if [ ! -f "$OVMF_CODE" ]; then
  echo "ERRO: firmware UEFI (OVMF) nao encontrado. Instale com: brew install qemu swtpm" >&2
  exit 1
fi
ACCEL="hvf:tcg"'''
        titulo = "macOS/HVF"
    else:
        ovmf_bloco = '''OVMF_CODE=""; OVMF_VARS_SRC=""
for par in \\
  "/usr/share/OVMF/OVMF_CODE_4M.secboot.fd /usr/share/OVMF/OVMF_VARS_4M.secboot.fd" \\
  "/usr/share/OVMF/OVMF_CODE_4M.ms.fd /usr/share/OVMF/OVMF_VARS_4M.ms.fd" \\
  "/usr/share/OVMF/OVMF_CODE.secboot.fd /usr/share/OVMF/OVMF_VARS.secboot.fd" \\
  "/usr/share/edk2/ovmf/OVMF_CODE.secboot.4m.fd /usr/share/edk2/ovmf/OVMF_VARS.4m.fd" \\
  "/usr/share/edk2/x64/OVMF_CODE.secboot.4m.fd /usr/share/edk2/x64/OVMF_VARS.4m.fd" \\
  "/usr/share/OVMF/OVMF_CODE.fd /usr/share/OVMF/OVMF_VARS.fd"; do
  set -- $par
  if [ -f "$1" ] && [ -f "$2" ]; then OVMF_CODE="$1"; OVMF_VARS_SRC="$2"; break; fi
done
if [ -z "$OVMF_CODE" ]; then
  echo "ERRO: firmware UEFI com Secure Boot (OVMF) nao encontrado." >&2
  echo "Instale:  sudo apt install ovmf swtpm   (Debian/Ubuntu)" >&2
  echo "          sudo dnf install edk2-ovmf swtpm   (Fedora/RHEL)" >&2
  echo "          sudo pacman -S edk2-ovmf swtpm   (Arch)" >&2
  exit 1
fi
ACCEL="kvm:tcg"
[ -w /dev/kvm ] || echo "AVISO: /dev/kvm inacessivel — a VPS vai rodar lenta (emulacao). Ative a virtualizacao na BIOS e adicione seu usuario ao grupo kvm."'''
        titulo = "Linux/KVM"

    iso = cfg.get("iso") or "windows11.iso"
    virtio = cfg.get("virtio_iso") or ""
    if virtio:
        linha_virtio = f'  [ -f "{virtio}" ] && ARGS+=(-drive "file={virtio},media=cdrom,if=ide,index=2")'
    else:
        linha_virtio = '  [ -f "$DIR/virtio-win.iso" ] && ARGS+=(-drive "file=$DIR/virtio-win.iso,media=cdrom,if=ide,index=2")'
    return f'''#!/usr/bin/env bash
# iniciar-vps.sh — Apolo VPS ({titulo})
# Uso: ./iniciar-vps.sh            (uso normal, sem tela; conecte pelo Windows App)
#      ./iniciar-vps.sh --instalar (primeira instalacao, com tela e ISOs)
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALAR=0
[ "${{1:-}}" = "--instalar" ] && INSTALAR=1

{ovmf_bloco}

command -v qemu-system-x86_64 >/dev/null || {{ echo "ERRO: qemu-system-x86_64 nao encontrado. Rode: python3 apolo_vps.py verificar" >&2; exit 1; }}
command -v swtpm >/dev/null || {{ echo "ERRO: swtpm (TPM 2.0) nao encontrado. Rode: python3 apolo_vps.py verificar" >&2; exit 1; }}
[ -f "$DIR/disco.qcow2" ] || {{ echo "ERRO: disco.qcow2 nao existe. Gere a VPS de novo: python3 apolo_vps.py gerar" >&2; exit 1; }}

[ -f "$DIR/OVMF_VARS.fd" ] || cp "$OVMF_VARS_SRC" "$DIR/OVMF_VARS.fd"
mkdir -p "$DIR/tpm"
if [ ! -S "$DIR/tpm/swtpm-sock" ]; then
  swtpm socket --tpm2 --tpmstate dir="$DIR/tpm" --ctrl type=unixio,path="$DIR/tpm/swtpm-sock" --daemon
fi

ARGS=(
  -name "{cfg['nome']}"
  -machine "q35,smm=on,accel=$ACCEL"
  -cpu host
  -m {cfg['ram_mb']}
  -smp {cfg['vcpus']}
  -global driver=cfi.pflash01,property=secure,value=on
  -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE"
  -drive "if=pflash,format=raw,file=$DIR/OVMF_VARS.fd"
  -chardev "socket,id=chrtpm,path=$DIR/tpm/swtpm-sock"
  -tpmdev emulator,id=tpm0,chardev=chrtpm
  -device tpm-tis,tpmdev=tpm0
  -device virtio-scsi-pci,id=scsi0
  -drive "file=$DIR/disco.qcow2,format=qcow2,if=none,id=disk0,cache=writeback,discard=unmap"
  -device scsi-hd,drive=disk0,bus=scsi0.0
  -netdev "user,id=net0,{','.join(hostfwd(cfg['rede'], int(porta)))}"
  -device virtio-net-pci,netdev=net0
  -device qemu-xhci
  -device usb-tablet
  -vga qxl
  -spice port=5930,addr=127.0.0.1,disable-ticketing=on
  -qmp "unix:$DIR/qmp.sock,server,nowait"
  -pidfile "$DIR/qemu.pid"
)

if [ "$INSTALAR" = "1" ]; then
  ISO_WIN="{iso}"
  [ -f "$ISO_WIN" ] || ISO_WIN="$DIR/windows11.iso"
  [ -f "$ISO_WIN" ] || {{ echo "ERRO: ISO do Windows 11 nao encontrada. Baixe a oficial em {URL_WINDOWS11} e salve como windows11.iso nesta pasta (ou gere de novo com --iso)." >&2; exit 1; }}
  ARGS+=(-drive "file=$ISO_WIN,media=cdrom,if=ide,index=0")
  ARGS+=(-drive "file=$DIR/autounattend.iso,media=cdrom,if=ide,index=1")
{linha_virtio}
  ARGS+=(-boot order=d,menu=on -display default)
  echo "Instalando o Windows 11 Pro (automatico). Acompanhe na janela que abriu."
else
  ARGS+=(-boot order=c,menu=on -display none)
  echo "{cfg['nome']} iniciando (sem tela). Conecte pelo Windows App em {cfg['host_endereco']}:{porta} — usuario .\\{cfg['usuario']}"
  echo "Tela local de emergencia: cliente SPICE em 127.0.0.1:5930 (ex.: remote-viewer spice://127.0.0.1:5930)"
fi

exec qemu-system-x86_64 "${{ARGS[@]}}"
'''


def gerar_iniciar_ps1(cfg: dict) -> str:
    porta = cfg["porta_rdp"]
    return f'''# iniciar-vps.ps1 — Apolo VPS (Windows/WHPX)
# Uso: .\\iniciar-vps.ps1            (uso normal; conecte pelo Windows App)
#      .\\iniciar-vps.ps1 -Instalar  (primeira instalacao, com tela e ISOs)
param([switch]$Instalar)
$ErrorActionPreference = "Stop"
$Dir = Split-Path -Parent $MyInvocation.MyCommand.Path

$Qemu = "C:\\Program Files\\qemu\\qemu-system-x86_64.exe"
if (-not (Test-Path $Qemu)) {{
    $cmd = Get-Command qemu-system-x86_64 -ErrorAction SilentlyContinue
    if ($cmd) {{ $Qemu = $cmd.Source }} else {{
        Write-Host "ERRO: QEMU nao encontrado. Instale com: winget install SoftwareFreedomConservancy.QEMU"
        exit 1
    }}
}}
$OvmfCode = "C:\\Program Files\\qemu\\share\\edk2-x86_64-code.fd"
$OvmfVarsSrc = "C:\\Program Files\\qemu\\share\\edk2-i386-vars.fd"
if (-not (Test-Path $OvmfCode)) {{
    Write-Host "ERRO: firmware UEFI (edk2/OVMF) nao encontrado na instalacao do QEMU."
    exit 1
}}
# TPM 2.0 no host Windows: o QEMU para Windows nao traz o swtpm embutido.
# Sem TPM 2.0 o instalador do Windows 11 nao avanca (e nao usamos bypass).
if (-not (Get-Command swtpm -ErrorAction SilentlyContinue)) {{
    Write-Host "ERRO: swtpm (emulador de TPM 2.0) nao encontrado neste Windows."
    Write-Host "Opcoes honestas:"
    Write-Host "  1) Rodar a VPS num host Linux (recomendado): o iniciar-vps.sh cuida de tudo."
    Write-Host "  2) Instalar o swtpm via MSYS2 (pacman -S mingw-w64-x86_64-swtpm) e repetir."
    Write-Host "Este aplicativo NAO usa truques para pular a exigencia de TPM/Secure Boot."
    exit 1
}}
if (-not (Test-Path "$Dir\\disco.qcow2")) {{
    Write-Host "ERRO: disco.qcow2 nao existe. Gere a VPS de novo: python apolo_vps.py gerar"
    exit 1
}}
if (-not (Test-Path "$Dir\\OVMF_VARS.fd")) {{ Copy-Item $OvmfVarsSrc "$Dir\\OVMF_VARS.fd" }}
New-Item -ItemType Directory -Force -Path "$Dir\\tpm" | Out-Null
Start-Process swtpm -ArgumentList "socket --tpm2 --tpmstate dir=`"$Dir\\tpm`" --ctrl type=tcp,host=127.0.0.1,port=2321" -WindowStyle Hidden

$args = @(
    "-name", "{cfg['nome']}",
    "-machine", "q35,smm=on,accel=whpx:tcg",
    "-cpu", "qemu64",
    "-m", "{cfg['ram_mb']}",
    "-smp", "{cfg['vcpus']}",
    "-global", "driver=cfi.pflash01,property=secure,value=on",
    "-drive", "if=pflash,format=raw,readonly=on,file=$OvmfCode",
    "-drive", "if=pflash,format=raw,file=$Dir\\OVMF_VARS.fd",
    "-chardev", "socket,id=chrtpm,host=127.0.0.1,port=2321",
    "-tpmdev", "emulator,id=tpm0,chardev=chrtpm",
    "-device", "tpm-tis,tpmdev=tpm0",
    "-device", "virtio-scsi-pci,id=scsi0",
    "-drive", "file=$Dir\\disco.qcow2,format=qcow2,if=none,id=disk0,cache=writeback,discard=unmap",
    "-device", "scsi-hd,drive=disk0,bus=scsi0.0",
    "-netdev", "user,id=net0,{','.join(hostfwd(cfg['rede'], int(porta)))}",
    "-device", "virtio-net-pci,netdev=net0",
    "-device", "qemu-xhci",
    "-device", "usb-tablet",
    "-vga", "qxl",
    "-spice", "port=5930,addr=127.0.0.1,disable-ticketing=on",
    "-qmp", "tcp:127.0.0.1:4444,server,nowait",
    "-pidfile", "$Dir\\qemu.pid"
)
if ($Instalar) {{
    $iso = "{cfg.get('iso') or ''}"
    if (-not $iso -or -not (Test-Path $iso)) {{ $iso = "$Dir\\windows11.iso" }}
    if (-not (Test-Path $iso)) {{
        Write-Host "ERRO: ISO do Windows 11 nao encontrada. Baixe a oficial em {URL_WINDOWS11} e salve como windows11.iso nesta pasta."
        exit 1
    }}
    $args += @("-drive", "file=$iso,media=cdrom,if=ide,index=0")
    $args += @("-drive", "file=$Dir\\autounattend.iso,media=cdrom,if=ide,index=1")
    if (Test-Path "$Dir\\virtio-win.iso") {{
        $args += @("-drive", "file=$Dir\\virtio-win.iso,media=cdrom,if=ide,index=2")
    }}
    $args += @("-boot", "order=d,menu=on", "-display", "default")
    Write-Host "Instalando o Windows 11 Pro (automatico)..."
}} else {{
    $args += @("-boot", "order=c,menu=on", "-display", "none")
    Write-Host "{cfg['nome']} iniciando. Conecte pelo Windows App em {cfg['host_endereco']}:{porta} - usuario .\\{cfg['usuario']}"
}}
& $Qemu @args
'''


def gerar_iniciar_bat() -> str:
    return (
        "@echo off\r\n"
        "REM iniciar-vps.bat — Apolo VPS (chama o script PowerShell)\r\n"
        "powershell -NoProfile -ExecutionPolicy Bypass -File \"%~dp0iniciar-vps.ps1\" %*\r\n"
    )


def gerar_parar_sh(cfg: dict) -> str:
    return f'''#!/usr/bin/env bash
# parar-vps.sh — Apolo VPS: desliga o Windows com seguranca (QMP system_powerdown)
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -S "$DIR/qmp.sock" ]; then
  python3 - "$DIR/qmp.sock" <<'PYEOF'
import json, socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(5)
s.connect(sys.argv[1])
f = s.makefile("rw", encoding="utf-8", newline="\\n")
f.readline()
f.write(json.dumps({{"execute": "qmp_capabilities"}}) + "\\n"); f.flush(); f.readline()
f.write(json.dumps({{"execute": "system_powerdown"}}) + "\\n"); f.flush()
print(f.readline().strip())
PYEOF
  echo "Sinal de desligamento enviado ao Windows. Aguardando..."
  for i in $(seq 1 60); do
    [ -f "$DIR/qemu.pid" ] || exit 0
    kill -0 "$(cat "$DIR/qemu.pid")" 2>/dev/null || exit 0
    sleep 2
  done
  echo "O Windows nao desligou a tempo; encerrando o QEMU."
fi
[ -f "$DIR/qemu.pid" ] && kill "$(cat "$DIR/qemu.pid")" 2>/dev/null || true
'''


def gerar_systemd(cfg: dict, pasta: Path) -> str:
    return f"""[Unit]
Description=Apolo VPS — {cfg['nome']} (Windows 11 no QEMU)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={pasta}
ExecStart=/bin/bash {pasta}/iniciar-vps.sh
ExecStop=/bin/bash {pasta}/parar-vps.sh
Restart=on-failure
RestartSec=10
TimeoutStopSec=150

[Install]
WantedBy=multi-user.target
"""


# ---------------------------------------------------------------------------
# Pacote Windows App: .rdp + guias de conexão
# ---------------------------------------------------------------------------

def gerar_rdp(cfg: dict) -> str:
    endereco = f"{cfg['host_endereco']}:{cfg['porta_rdp']}"
    linhas = [
        f"full address:s:{endereco}",
        f"username:s:.\\{cfg['usuario']}",
        "prompt for credentials:i:1",
        "authentication level:i:2",
        "enablecredsspsupport:i:1",
        "screen mode id:i:2",
        "desktopwidth:i:1920",
        "desktopheight:i:1080",
        "session bpp:i:32",
        "compression:i:1",
        "keyboardhook:i:2",
        "displayconnectionbar:i:1",
        "autoreconnection enabled:i:1",
        "audiomode:i:0",
        "redirectclipboard:i:1",
        "redirectprinters:i:1",
        "redirectcomports:i:0",
        "redirectsmartcards:i:0",
        "drivestoredirect:s:*",
        "gatewayhostname:s:",
        "gatewayusagemethod:i:0",
        "disable wallpaper:i:0",
        "allow font smoothing:i:1",
    ]
    return "\r\n".join(linhas) + "\r\n"


def _tabela_windows_app(cfg: dict) -> list[tuple[str, str, str]]:
    endereco = f"{cfg['host_endereco']}:{cfg['porta_rdp']}"
    return [
        ("Windows 11 Pro/Enterprise/Education no PC remoto (Home não aceita conexões)",
         "A VPS instala o Windows 11 Pro (autounattend.xml)", "Gerado ✔"),
        ("Área de Trabalho Remota ativada no PC remoto",
         "pos-instalacao.ps1 ativa (fDenyTSConnections=0) no 1º logon", "Gerado ✔"),
        ("PC ligado e acordado (sem suspensão/hibernação)",
         "pos-instalacao.ps1 põe suspensão/hibernação em Nunca (powercfg)", "Gerado ✔"),
        ("Conta autorizada a conectar (admin ou grupo Usuários da Área de Trabalho Remota)",
         f"Conta local administradora '{cfg['usuario']}' criada e adicionada ao grupo RDP", "Gerado ✔"),
        ("Senha da conta (PIN do Windows Hello NÃO serve para RDP)",
         "Senha forte gerada automaticamente — está em config.json (host)", "Gerado ✔"),
        ("NLA (Autenticação em Nível de Rede) ativa",
         "pos-instalacao.ps1 mantém NLA ligada; .rdp usa CredSSP", "Gerado ✔"),
        ("Firewall liberando RDP (TCP 3389 e UDP 3389)",
         "pos-instalacao.ps1 libera o grupo Remote Desktop + regras próprias", "Gerado ✔"),
        ("Caminho de rede até o PC (mesma rede, VPN ou porta encaminhada)",
         f"QEMU encaminha a porta {cfg['porta_rdp']} do host para a 3389 da VPS (modo: {cfg['rede']})", "Gerado ✔"),
        ("Nome do PC / endereço para digitar no app",
         endereco, "Preenchido ✔"),
        ("Conta de usuário para digitar no app",
         f".\\{cfg['usuario']}", "Preenchido ✔"),
        ("Gateway de Área de Trabalho Remota",
         "Nenhum — deixe o campo vazio", "Preenchido ✔"),
        ("Nome amigável da conexão",
         cfg["nome"], "Preenchido ✔"),
        ("Arquivo .rdp (atalho opcional)",
         f"{cfg['nome']}.rdp nesta pasta, já com endereço e usuário", "Gerado ✔"),
        ("Windows App instalado no seu aparelho",
         "Você instala grátis: Play Store / App Store / Microsoft Store / Mac App Store", "Você faz (1 min)"),
        ("Acesso de fora de casa com segurança",
         "Guia Tailscale incluído abaixo (não exponha a 3389 na internet)", "Guia incluído ✔"),
    ]


def gerar_conexao_md(cfg: dict) -> str:
    endereco = f"{cfg['host_endereco']}:{cfg['porta_rdp']}"
    tabela = "\n".join(
        f"| {pede} | {gerado} | {status} |"
        for pede, gerado, status in _tabela_windows_app(cfg)
    )
    return f"""# Conectar na {cfg['nome']} pelo Windows App

Sua VPS Windows 11 já sai pronta para o **Windows App** (o aplicativo
oficial da Microsoft para conectar em computadores remotos via RDP).
Este guia traz **todos os campos que o app pede, já preenchidos**.

## Os campos que o Windows App pede (copie e cole)

| Campo no Windows App | O que digitar |
|---|---|
| **Nome do PC** (endereço) | `{endereco}` |
| **Conta de usuário** | `.\\{cfg['usuario']}` |
| **Senha** | A senha gerada pelo Apolo VPS — abra `config.json` nesta pasta (campo `senha`) |
| **Nome amigável** (opcional) | `{cfg['nome']}` |
| **Gateway** | Nenhum — deixe vazio |

> ⚠️ Use a **senha da conta**, não um PIN do Windows Hello: o RDP não
> aceita PIN. A senha está guardada só no `config.json` desta pasta —
> trate esse arquivo como uma chave.

## Passo a passo por aparelho

### Android (celular/tablet)
1. Instale o **Windows App** na Google Play Store e abra.
2. Toque em **+** → **Conexão de PC**.
3. Em **Nome do PC**, digite `{endereco}`.
4. Em **Conta de usuário**, toque em **+** e adicione `.\\{cfg['usuario']}` com a senha do `config.json`.
5. Toque em **Salvar**, depois toque no cartão da VPS para conectar.

### iPhone / iPad (iOS/iPadOS)
1. Instale o **Windows App** na App Store e abra (permita o acesso à rede local).
2. Toque em **+** → **PC**.
3. Em **Nome do PC**, digite `{endereco}`; em **Conta de usuário**, adicione `.\\{cfg['usuario']}` e a senha.
4. Toque em **Salvar** e depois no cartão da VPS.

### macOS
1. Instale o **Windows App** na Mac App Store e abra.
2. Vá em **Dispositivos** → **+** → **Adicionar PC**.
3. **Nome do PC**: `{endereco}` · **Conta de usuário**: `.\\{cfg['usuario']}` + senha.
4. Clique em **Adicionar** e depois no cartão da VPS.

### Windows (outro PC)
1. Instale o **Windows App** na Microsoft Store e abra.
2. Vá em **Dispositivos** → **+** → **Adicionar PC**.
3. **Nome do PC**: `{endereco}` · **Conta de usuário**: `.\\{cfg['usuario']}` + senha.
4. Clique em **Adicionar** (ou **Adicionar e conectar**).

### Atalho: arquivo .rdp
O arquivo `{cfg['nome']}.rdp` nesta pasta já vem com endereço, usuário,
NLA e redirecionamentos (área de transferência, impressoras e unidades).
No Windows, um duplo clique nele abre a conexão; no Windows App, você
também pode adicioná-lo/importá-lo onde a plataforma permitir.

## O que o Windows App pede × o que este app já gerou

| O Windows App / RDP pede | O Apolo VPS já fez | Status |
|---|---|---|
{tabela}

## Conectar de fora de casa (com segurança): Tailscale

**Não** abra a porta 3389 do roteador para a internet: RDP exposto é
alvo constante de ataques. O jeito certo e gratuito é uma VPN:

1. No **computador host** (onde a VPS roda), instale o Tailscale
   ({URL_TAILSCALE}) e entre com sua conta.
2. No **celular/PC de onde você vai conectar**, instale o Tailscale e
   entre com a **mesma conta**.
3. No host, rode `tailscale ip -4` para ver o IP (começa com `100.`).
4. Gere a VPS nesse modo (ou ajuste o endereço):
   `python3 apolo_vps.py gerar --rede tailscale --host-endereco 100.x.y.z`
5. No Windows App, use `100.x.y.z:{cfg['porta_rdp']}` como Nome do PC.

Assim, só os seus aparelhos enxergam a VPS — de qualquer lugar do mundo.

## Solução de problemas

| Problema | Causa provável e correção |
|---|---|
| "Suas credenciais não funcionaram" | Use a **senha** (não PIN), usuário como `.\\{cfg['usuario']}` e confira a senha no `config.json`. |
| "Não foi possível conectar" / tempo esgotado | A VPS está ligada? Rode `python3 apolo_vps.py status`. Confira se o endereço é `{endereco}` e se você está na mesma rede/VPN. |
| Conectava e parou | O host dormiu ou a VPS desligou. O host também precisa ficar acordado; no Linux, use o serviço `apolo-vps.service` gerado. |
| Erro de certificado | Esperado na primeira conexão (certificado autoassinado do RDP). Confira o endereço e continue. |
| "A edição Home não aceita" | Não é o seu caso: esta VPS usa Windows 11 **Pro**, que aceita Área de Trabalho Remota. |
| Tela preta / lenta | Reduza a resolução no Windows App (ex.: 1280×720) e desative animações; a VPS usa vídeo QXL/SPICE local. |
| Porta ocupada no host | Gere de novo com outra porta: `--porta-rdp 3390` (e use o novo endereço no app). |

## Fontes da pesquisa
- Microsoft Learn — Windows App: {URL_WINDOWS_APP}
- Requisitos de Área de Trabalho Remota (edição Pro, NLA, firewall, conta): Microsoft Learn e guias citados no README do projeto.
"""


def gerar_conexao_txt(cfg: dict) -> str:
    md = gerar_conexao_md(cfg)
    # Versão texto simples: remove marcações básicas de Markdown
    txt = re.sub(r"^#{1,6}\s*", "", md, flags=re.MULTILINE)
    txt = txt.replace("**", "").replace("`", "")
    return txt


def gerar_leia_me_vps(cfg: dict) -> str:
    endereco = f"{cfg['host_endereco']}:{cfg['porta_rdp']}"
    return f"""============================================================
  {cfg['nome']} — VPS Windows 11 gerada pelo Apolo VPS
============================================================
Disco:        {cfg['disco']} (qcow2 esparso — cresce conforme o uso,
              nao ocupa 2 TB de uma vez)
RAM:          {cfg['ram_mb'] // 1024} GB   vCPUs: {cfg['vcpus']}
Usuario:      .\\{cfg['usuario']}
Senha:        no arquivo config.json desta pasta (campo "senha")
Endereco RDP: {endereco}   (modo de rede: {cfg['rede']})

PASSOS:
1) Verifique o host:      python3 apolo_vps.py verificar
2) Instale o Windows:     ./iniciar-vps.sh --instalar
   (Windows: .\\iniciar-vps.ps1 -Instalar | macOS: ./iniciar-vps-macos.sh --instalar)
   A instalacao e automatica (Windows 11 Pro, pt-BR). Ao final, a
   pos-instalacao ativa a Area de Trabalho Remota sozinha.
3) Uso normal:            ./iniciar-vps.sh
4) Conecte pelo Windows App seguindo CONEXAO-WINDOWS-APP.txt
   (ou abra {cfg['nome']}.rdp).

ARQUIVOS DESTA PASTA:
- disco.qcow2 ........... disco de {cfg['disco']} da VPS
- config.json ........... configuracao + senha (GUARDE BEM)
- autounattend.xml ...... instalacao automatica do Windows
- autounattend.iso ...... a mesma coisa em ISO (anexada na instalacao)
- pos-instalacao.ps1 .... ativa RDP/firewall/energia/drivers no Windows
- iniciar-vps.sh ........ inicia a VPS (Linux/KVM)
- iniciar-vps.ps1/.bat .. inicia a VPS (Windows/WHPX)
- iniciar-vps-macos.sh .. inicia a VPS (macOS/HVF)
- parar-vps.sh .......... desliga o Windows com seguranca (QMP)
- apolo-vps.service ..... servico systemd (VPS sobe com o servidor Linux)
- {cfg['nome']}.rdp ........... conexao pronta (endereco + usuario)
- CONEXAO-WINDOWS-APP.* . guia completo do Windows App
- qemu-comando.txt ...... comandos QEMU usados (transparencia)

SEGURANCA: nao exponha a porta {cfg['porta_rdp']} na internet.
Para conectar de fora, use o Tailscale (guia no CONEXAO-WINDOWS-APP).
============================================================
"""


# ---------------------------------------------------------------------------
# Comando: gerar
# ---------------------------------------------------------------------------

def validar_config(cfg: dict) -> None:
    if int(cfg["ram_mb"]) < RAM_MIN_MB:
        raise ValueError(
            f"RAM insuficiente: {cfg['ram_mb']} MB. O Windows 11 exige pelo menos "
            f"{RAM_MIN_MB // 1024} GB (recomendado {RAM_PADRAO_MB // 1024} GB)."
        )
    if int(cfg["vcpus"]) < 2:
        raise ValueError("vCPUs insuficientes: o Windows 11 exige pelo menos 2 vCPUs.")
    if parse_disco_bytes(cfg["disco"]) < parse_disco_bytes("64G"):
        raise ValueError("Disco insuficiente: o Windows 11 exige pelo menos 64 GB.")
    if not (1 <= int(cfg["porta_rdp"]) <= 65535):
        raise ValueError(f"Porta RDP inválida: {cfg['porta_rdp']}")
    if cfg["rede"] not in REDES:
        raise ValueError(f"Modo de rede inválido: {cfg['rede']} (use: {', '.join(REDES)})")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,20}", str(cfg["usuario"])):
        raise ValueError("Usuário inválido: use letras, números, ponto, hífen ou sublinhado (máx. 20).")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,15}", str(cfg["nome"])):
        raise ValueError("Nome da VPS inválido: use letras, números e hífen (máx. 15, limite do nome do PC).")


def montar_config(nome=NOME_PADRAO, ram_mb=None, vcpus=VCPU_PADRAO,
                  disco=DISCO_PADRAO, porta_rdp=PORTA_RDP_PADRAO,
                  usuario=USUARIO_PADRAO, senha=None, chave_windows=None,
                  iso=None, virtio_iso=None, rede="local",
                  host_endereco=None) -> dict:
    cfg = {
        "nome": nome,
        "ram_mb": int(ram_mb) if ram_mb is not None else ram_sugerida_mb(),
        "vcpus": int(vcpus),
        "disco": disco,
        "porta_rdp": int(porta_rdp),
        "usuario": usuario,
        "senha": senha or gerar_senha(),
        "chave_windows": chave_windows or None,
        "iso": iso or None,
        "virtio_iso": virtio_iso or None,
        "rede": rede,
        "host_endereco": endereco_padrao(rede, host_endereco),
        "criado_em": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "app": f"{APP_NOME} v{VERSAO}",
    }
    validar_config(cfg)
    return cfg


def gerar(pasta: Path, cfg: dict, sem_disco: bool = False,
          baixar_virtio: bool = False, confirmar=lambda msg: False) -> dict:
    """Cria a pasta da VPS com tudo. Retorna um resumo do que foi gerado."""
    validar_config(cfg)
    pasta = Path(pasta)
    pasta.mkdir(parents=True, exist_ok=True)
    avisos: list[str] = []

    # Espaço livre do host (o disco é esparso, mas avisar é honesto)
    try:
        livre = shutil.disk_usage(pasta).free
        if livre < 80 * 1024**3:
            avisos.append(
                f"Espaço livre baixo no host ({livre // 1024**3} GB). O disco de "
                f"{cfg['disco']} é esparso e cresce com o uso, mas o Windows + "
                "atualizações precisam de dezenas de GB livres."
            )
    except Exception:
        pass

    # Download opcional dos drivers virtio-win (URL oficial do Fedora)
    if baixar_virtio and not cfg.get("virtio_iso"):
        destino = pasta / "virtio-win.iso"
        if confirmar(f"Baixar os drivers virtio-win oficiais de {URL_VIRTIO_WIN} para {destino}?"):
            try:
                urllib.request.urlretrieve(URL_VIRTIO_WIN, destino)
                cfg["virtio_iso"] = str(destino)
            except Exception as e:  # pragma: no cover - depende de rede
                avisos.append(f"Não foi possível baixar o virtio-win ({e}). Baixe manualmente de {URL_VIRTIO_WIN}")
        else:
            avisos.append(f"Download do virtio-win não confirmado. Baixe de {URL_VIRTIO_WIN} e gere com --virtio-iso.")

    # Arquivos de configuração e instalação automática
    autounattend = gerar_autounattend(cfg)
    pos = gerar_pos_instalacao(cfg)
    setupcomplete = gerar_setupcomplete()
    escrever(pasta / "autounattend.xml", autounattend)
    escrever(pasta / "pos-instalacao.ps1", pos)
    escrever(pasta / "setupcomplete.cmd", setupcomplete)
    criar_iso_autounattend(pasta / "autounattend.iso", {
        "autounattend.xml": autounattend.encode("utf-8"),
        "pos-instalacao.ps1": pos.encode("utf-8"),
        "setupcomplete.cmd": setupcomplete.encode("utf-8"),
    })

    config_path = escrever(pasta / "config.json",
                           json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    proteger_arquivo(config_path)

    # Scripts de inicialização + serviço
    escrever(pasta / "iniciar-vps.sh", gerar_iniciar_sh(cfg, macos=False), executavel=True)
    escrever(pasta / "iniciar-vps-macos.sh", gerar_iniciar_sh(cfg, macos=True), executavel=True)
    escrever(pasta / "iniciar-vps.ps1", gerar_iniciar_ps1(cfg))
    escrever(pasta / "iniciar-vps.bat", gerar_iniciar_bat())
    escrever(pasta / "parar-vps.sh", gerar_parar_sh(cfg), executavel=True)
    escrever(pasta / "apolo-vps.service", gerar_systemd(cfg, pasta.resolve()))
    escrever(pasta / "qemu-comando.txt", gerar_qemu_comando_txt(cfg))

    # Pacote Windows App
    escrever(pasta / f"{cfg['nome']}.rdp", gerar_rdp(cfg))
    escrever(pasta / "CONEXAO-WINDOWS-APP.md", gerar_conexao_md(cfg))
    escrever(pasta / "CONEXAO-WINDOWS-APP.txt", gerar_conexao_txt(cfg))
    escrever(pasta / "LEIA-ME-DA-VPS.txt", gerar_leia_me_vps(cfg))

    # Disco de 2 TB (qcow2 esparso)
    disco_path = pasta / "disco.qcow2"
    disco_criado = False
    if sem_disco:
        avisos.append("Modo --sem-disco: disco.qcow2 não criado (somente para testes).")
    else:
        qemu_img = shutil.which("qemu-img")
        if qemu_img:
            subprocess.run(
                [qemu_img, "create", "-f", "qcow2", str(disco_path), cfg["disco"]],
                check=True, capture_output=True, text=True,
            )
            disco_criado = True
        else:
            escrever(pasta / "disco-PENDENTE.txt",
                     "O qemu-img não foi encontrado neste host, então o disco ainda não foi criado.\n"
                     "Instale o QEMU (rode: python3 apolo_vps.py verificar) e depois crie o disco com:\n\n"
                     f"  qemu-img create -f qcow2 disco.qcow2 {cfg['disco']}\n\n"
                     "Ou gere a VPS de novo — com o QEMU instalado, o disco é criado automaticamente.\n")
            avisos.append("qemu-img não encontrado: disco.qcow2 pendente (veja disco-PENDENTE.txt).")

    if cfg["rede"] == "publico":
        avisos.append(
            "ATENÇÃO: modo 'publico' escuta em todas as interfaces do host. "
            "NÃO exponha a porta RDP diretamente na internet — prefira --rede tailscale."
        )

    arquivos = sorted(p.name for p in pasta.iterdir() if p.is_file())
    return {
        "pasta": str(pasta),
        "arquivos": arquivos,
        "disco_criado": disco_criado,
        "avisos": avisos,
        "endereco_rdp": f"{cfg['host_endereco']}:{cfg['porta_rdp']}",
        "usuario": f".\\{cfg['usuario']}",
    }


# ---------------------------------------------------------------------------
# Comando: verificar (host)
# ---------------------------------------------------------------------------

COMANDOS_INSTALACAO = {
    "linux-debian": "sudo apt update && sudo apt install -y qemu-system-x86 qemu-utils ovmf swtpm swtpm-tools",
    "linux-fedora": "sudo dnf install -y qemu-kvm qemu-img edk2-ovmf swtpm swtpm-tools",
    "linux-arch": "sudo pacman -S qemu-full edk2-ovmf swtpm",
    "darwin": "brew install qemu swtpm",
    "windows": "winget install SoftwareFreedomConservancy.QEMU  (o swtpm no Windows: veja o iniciar-vps.ps1 — host Linux é o recomendado)",
}


def _distro_linux() -> str:
    try:
        texto = Path("/etc/os-release").read_text().lower()
        if any(d in texto for d in ("debian", "ubuntu", "mint")):
            return "linux-debian"
        if any(d in texto for d in ("fedora", "rhel", "centos", "rocky", "alma")):
            return "linux-fedora"
        if "arch" in texto:
            return "linux-arch"
    except Exception:
        pass
    return "linux-debian"


def verificar(pasta: Path | None = None) -> dict:
    sistema = sistema_atual()
    pasta = Path(pasta) if pasta else Path.cwd()
    try:
        livre_gb = shutil.disk_usage(pasta).free // 1024**3
    except Exception:
        livre_gb = None
    accel = None
    if sistema == "linux":
        accel = "KVM (/dev/kvm)" if os.access("/dev/kvm", os.R_OK | os.W_OK) else None
    elif sistema == "darwin":
        accel = "HVF (Hypervisor.framework)"
    else:
        accel = "WHPX (Windows Hypervisor Platform)"
    ovmf = encontrar_ovmf(sistema)
    checks = {
        "sistema": sistema,
        "python": platform.python_version(),
        "qemu-system-x86_64": shutil.which("qemu-system-x86_64"),
        "qemu-img": shutil.which("qemu-img"),
        "swtpm": shutil.which("swtpm"),
        "ovmf": f"{ovmf[0]}" if ovmf else None,
        "aceleracao": accel,
        "ram_total_mb": ram_total_mb(),
        "ram_sugerida_mb": ram_sugerida_mb(),
        "espaco_livre_gb": livre_gb,
        "tailscale": shutil.which("tailscale"),
    }
    chave_inst = _distro_linux() if sistema == "linux" else sistema
    checks["comando_instalacao"] = COMANDOS_INSTALACAO.get(chave_inst)
    checks["pronto_para_gerar"] = True  # gerar arquivos não exige QEMU
    checks["pronto_para_boot"] = bool(
        checks["qemu-system-x86_64"] and checks["qemu-img"] and checks["swtpm"] and ovmf
    )
    return checks


def imprimir_verificacao(checks: dict) -> None:
    def linha(rotulo, valor, ok=None):
        marca = "OK " if (valor if ok is None else ok) else "FALTA"
        print(f"  [{marca}] {rotulo}: {valor if valor else 'não encontrado'}")

    print(f"{APP_NOME} — verificação do host")
    print(f"  Sistema: {checks['sistema']} · Python {checks['python']}")
    linha("qemu-system-x86_64", checks["qemu-system-x86_64"])
    linha("qemu-img", checks["qemu-img"])
    linha("swtpm (TPM 2.0)", checks["swtpm"])
    linha("OVMF (UEFI + Secure Boot)", checks["ovmf"])
    linha("Aceleração", checks["aceleracao"])
    print(f"  RAM do host: {checks['ram_total_mb']} MB · RAM sugerida p/ VPS: {checks['ram_sugerida_mb']} MB")
    print(f"  Espaço livre: {checks['espaco_livre_gb']} GB (o disco de 2 TB é esparso)")
    linha("Tailscale (opcional, recomendado p/ acesso externo)", checks["tailscale"],
          ok=bool(checks["tailscale"]))
    print()
    if checks["pronto_para_boot"]:
        print("Host PRONTO para gerar e iniciar a VPS. Falta só a ISO oficial do Windows 11:")
        print(f"  {URL_WINDOWS11}")
    else:
        print("Para iniciar a VPS, instale o que falta (nada é instalado sem você rodar):")
        print(f"  {checks['comando_instalacao']}")
        print("Você já pode GERAR a pasta da VPS mesmo sem o QEMU:")
        print("  python3 apolo_vps.py gerar --pasta minha-vps")
    print(f"\nISO oficial do Windows 11: {URL_WINDOWS11}")
    print(f"Drivers virtio-win (Fedora): {URL_VIRTIO_WIN}")


# ---------------------------------------------------------------------------
# Comandos: iniciar / parar / status / snapshot
# ---------------------------------------------------------------------------

def carregar_config(pasta: Path) -> dict:
    caminho = Path(pasta) / "config.json"
    if not caminho.exists():
        raise FileNotFoundError(
            f"config.json não encontrado em {pasta}. Gere a VPS primeiro: "
            f"python3 apolo_vps.py gerar --pasta {pasta}"
        )
    return json.loads(caminho.read_text(encoding="utf-8"))


def _qmp(pasta: Path, comando: dict) -> dict | None:
    """Fala com o monitor QMP do QEMU (socket Unix ou TCP no Windows)."""
    try:
        if sistema_atual() == "windows":
            sock = socket.create_connection(("127.0.0.1", 4444), timeout=3)
        else:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(3)
            sock.connect(str(Path(pasta) / "qmp.sock"))
        f = sock.makefile("rw", encoding="utf-8", newline="\n")
        f.readline()  # saudação QMP
        f.write(json.dumps({"execute": "qmp_capabilities"}) + "\n")
        f.flush()
        f.readline()
        f.write(json.dumps(comando) + "\n")
        f.flush()
        resposta = f.readline()
        sock.close()
        return json.loads(resposta) if resposta else None
    except Exception:
        return None


def _pid_vivo(pasta: Path) -> int | None:
    pidfile = Path(pasta) / "qemu.pid"
    if not pidfile.exists():
        return None
    try:
        pid = int(pidfile.read_text().strip())
        os.kill(pid, 0)
        return pid
    except Exception:
        return None


def status(pasta: Path) -> dict:
    pasta = Path(pasta)
    cfg = carregar_config(pasta)
    pid = _pid_vivo(pasta)
    qmp_status = _qmp(pasta, {"execute": "query-status"}) if pid else None
    info_disco = None
    qemu_img = shutil.which("qemu-img")
    disco = pasta / "disco.qcow2"
    if qemu_img and disco.exists():
        out = subprocess.run([qemu_img, "info", "--output=json", str(disco)],
                             capture_output=True, text=True)
        if out.returncode == 0:
            try:
                info_disco = json.loads(out.stdout)
            except Exception:
                info_disco = None
    return {
        "nome": cfg["nome"],
        "rodando": pid is not None,
        "pid": pid,
        "qmp": (qmp_status or {}).get("return", {}).get("status") if qmp_status else None,
        "endereco_rdp": f"{cfg['host_endereco']}:{cfg['porta_rdp']}",
        "usuario": f".\\{cfg['usuario']}",
        "disco_virtual_bytes": (info_disco or {}).get("virtual-size"),
        "disco_real_bytes": (info_disco or {}).get("actual-size"),
        "disco_existe": disco.exists(),
    }


def iniciar(pasta: Path, instalar: bool = False) -> int:
    pasta = Path(pasta).resolve()
    cfg = carregar_config(pasta)
    sistema = sistema_atual()
    if sistema == "windows":
        script = pasta / "iniciar-vps.ps1"
        args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(script)]
        if instalar:
            args.append("-Instalar")
        return subprocess.run(args).returncode

    script = pasta / ("iniciar-vps-macos.sh" if sistema == "darwin" else "iniciar-vps.sh")
    args = ["/bin/bash", str(script)]
    if instalar:
        args.append("--instalar")
    print(f"Iniciando {cfg['nome']}... Conecte pelo Windows App em "
          f"{cfg['host_endereco']}:{cfg['porta_rdp']} (usuário .\\{cfg['usuario']})")
    return subprocess.run(args).returncode


def parar(pasta: Path, forcar: bool = False) -> dict:
    pasta = Path(pasta)
    pid = _pid_vivo(pasta)
    if pid is None:
        return {"parada": True, "detalhe": "A VPS não estava rodando."}
    if forcar:
        _qmp(pasta, {"execute": "quit"})
        try:
            os.kill(pid, 9)
        except Exception:
            pass
        return {"parada": True, "detalhe": "QEMU encerrado à força (quit/kill)."}
    resposta = _qmp(pasta, {"execute": "system_powerdown"})
    if resposta is not None:
        return {"parada": True, "detalhe": "Sinal de desligamento enviado ao Windows (system_powerdown). Aguarde alguns segundos."}
    return {"parada": False,
            "detalhe": "Não foi possível falar com o QMP. Use --forcar se necessário."}


def snapshot(pasta: Path, acao: str, nome: str | None = None) -> dict:
    pasta = Path(pasta)
    disco = pasta / "disco.qcow2"
    qemu_img = shutil.which("qemu-img")
    if not qemu_img:
        raise RuntimeError("qemu-img não encontrado. Rode: python3 apolo_vps.py verificar")
    if not disco.exists():
        raise FileNotFoundError(f"disco.qcow2 não encontrado em {pasta}")
    if acao == "listar":
        out = subprocess.run([qemu_img, "snapshot", "-l", str(disco)],
                             capture_output=True, text=True)
        return {"acao": acao, "saida": out.stdout.strip()}
    if not nome:
        raise ValueError(f"A ação '{acao}' precisa de um nome de snapshot.")
    flags = {"criar": "-c", "aplicar": "-a", "apagar": "-d"}
    if acao not in flags:
        raise ValueError("Ação inválida. Use: criar, listar, aplicar ou apagar.")
    if acao in ("aplicar", "apagar") and _pid_vivo(pasta):
        raise RuntimeError("Pare a VPS antes de aplicar/apagar snapshots.")
    out = subprocess.run([qemu_img, "snapshot", flags[acao], nome, str(disco)],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "qemu-img snapshot falhou")
    return {"acao": acao, "nome": nome, "saida": out.stdout.strip()}


# ---------------------------------------------------------------------------
# Interface gráfica (tkinter)
# ---------------------------------------------------------------------------

def gui() -> int:  # pragma: no cover - exige display
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
    except Exception as e:
        print(f"Interface gráfica indisponível ({e}). Use a CLI: python3 apolo_vps.py gerar")
        return 1

    janela = tk.Tk()
    janela.title(APP_NOME)
    janela.geometry("720x620")
    janela.minsize(640, 560)

    tk.Label(janela, text="☀ Apolo VPS — Windows 11 no QEMU (disco de 2 TB)",
             font=("TkDefaultFont", 14, "bold")).pack(pady=10)
    tk.Label(janela, text="Gera a VPS e tudo para conectar pelo Windows App (Microsoft).",
             fg="#555").pack()

    form = tk.Frame(janela)
    form.pack(padx=16, pady=12, fill="x")

    def campo(rotulo, linha, valor=""):
        tk.Label(form, text=rotulo, anchor="w").grid(row=linha, column=0, sticky="w", pady=3)
        entrada = tk.Entry(form, width=42)
        entrada.insert(0, valor)
        entrada.grid(row=linha, column=1, sticky="ew", pady=3)
        return entrada

    e_pasta = campo("Pasta da VPS:", 0, str(Path.cwd() / "minha-vps-win11"))
    e_nome = campo("Nome da VPS/PC:", 1, NOME_PADRAO)
    e_ram = campo("RAM (ex.: 8G):", 2, "8G")
    e_vcpu = campo("vCPUs:", 3, str(VCPU_PADRAO))
    e_porta = campo("Porta RDP no host:", 4, str(PORTA_RDP_PADRAO))
    e_usuario = campo("Usuário do Windows:", 5, USUARIO_PADRAO)
    tk.Label(form, text="Rede:", anchor="w").grid(row=6, column=0, sticky="w", pady=3)
    c_rede = ttk.Combobox(form, values=list(REDES), state="readonly", width=40)
    c_rede.set("local")
    c_rede.grid(row=6, column=1, sticky="ew", pady=3)
    e_iso = campo("ISO Windows 11 (oficial):", 7, "")

    def escolher_iso():
        caminho = filedialog.askopenfilename(filetypes=[("ISO", "*.iso")])
        if caminho:
            e_iso.delete(0, "end")
            e_iso.insert(0, caminho)

    tk.Button(form, text="Procurar…", command=escolher_iso).grid(row=7, column=2, padx=6)

    saida = tk.Text(janela, height=12, wrap="word")
    saida.pack(padx=16, pady=8, fill="both", expand=True)

    def log(texto):
        saida.insert("end", texto + "\n")
        saida.see("end")

    def ao_gerar():
        try:
            cfg = montar_config(
                nome=e_nome.get().strip() or NOME_PADRAO,
                ram_mb=parse_ram_mb(e_ram.get()),
                vcpus=int(e_vcpu.get()),
                porta_rdp=int(e_porta.get()),
                usuario=e_usuario.get().strip() or USUARIO_PADRAO,
                iso=e_iso.get().strip() or None,
                rede=c_rede.get(),
            )
            resultado = gerar(Path(e_pasta.get()), cfg)
            log(f"✔ VPS gerada em {resultado['pasta']}")
            log(f"  Endereço no Windows App: {resultado['endereco_rdp']} · usuário {resultado['usuario']}")
            log("  Senha: campo 'senha' do config.json (guarde bem).")
            for aviso in resultado["avisos"]:
                log(f"  ⚠ {aviso}")
            log("Próximo passo: botão 'Instalar Windows' (1ª vez) e depois 'Iniciar VPS'.")
        except Exception as e:
            messagebox.showerror(APP_NOME, str(e))

    def ao_verificar():
        checks = verificar(Path(e_pasta.get() or "."))
        log("— Verificação do host —")
        for chave, valor in checks.items():
            log(f"  {chave}: {valor}")

    def ao_iniciar(instalar=False):
        try:
            log("Iniciando a VPS (a janela do QEMU abre na instalação)…")
            janela.after(100, lambda: iniciar(Path(e_pasta.get()), instalar=instalar))
        except Exception as e:
            messagebox.showerror(APP_NOME, str(e))

    def ao_status():
        try:
            log(json.dumps(status(Path(e_pasta.get())), ensure_ascii=False, indent=2))
        except Exception as e:
            messagebox.showerror(APP_NOME, str(e))

    botoes = tk.Frame(janela)
    botoes.pack(pady=6)
    tk.Button(botoes, text="Gerar VPS", command=ao_gerar).pack(side="left", padx=4)
    tk.Button(botoes, text="Verificar host", command=ao_verificar).pack(side="left", padx=4)
    tk.Button(botoes, text="Instalar Windows", command=lambda: ao_iniciar(True)).pack(side="left", padx=4)
    tk.Button(botoes, text="Iniciar VPS", command=lambda: ao_iniciar(False)).pack(side="left", padx=4)
    tk.Button(botoes, text="Status", command=ao_status).pack(side="left", padx=4)

    log("Dica: para conectar de fora de casa, use a rede 'tailscale' (seguro).")
    log(f"ISO oficial do Windows 11: {URL_WINDOWS11}")
    janela.mainloop()
    return 0


# ---------------------------------------------------------------------------
# Download oficial do Windows 11 (Microsoft)
# ---------------------------------------------------------------------------
# Resolve o link oficial da ISO do Windows 11 (multi-edição, inclui a
# edição Pro — é ela que o autounattend.xml instala) usando o mesmo
# serviço público de download da Microsoft que a página oficial usa:
# página de download -> ProductEditionId -> permissão de sessão
# (vlscppe) -> desafio ov-df -> tabela de SKUs -> link temporário
# (válido por ~24 h) em software.download.prss.microsoft.com.
# Nenhum espelho de terceiros é usado. A Microsoft pode recusar
# pedidos repetidos em sequência (bloqueio temporário de IP); nesse
# caso o comando orienta baixar pela página oficial no navegador.

MS_API = "https://www.microsoft.com/software-download-connector/api"
MS_PROFILE = "606624d44113"
MS_OVDF_INSTANCE = "560dc9f3-1aa5-4a2f-b63c-9e18f8d0e175"
MS_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
IDIOMAS_MS = {
    "pt-BR": ("pt-br", "Brazilian Portuguese"),
    "en-US": ("en-us", "English"),
}


def _ms_get(url: str, referer: str | None = None, timeout: int = 60) -> str:
    cabecalhos = {"User-Agent": MS_UA, "Accept": "*/*"}
    if referer:
        cabecalhos["Referer"] = referer
    pedido = urllib.request.Request(url, headers=cabecalhos)
    with urllib.request.urlopen(pedido, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


def extrair_product_edition_id(html: str) -> str:
    m = re.search(r'<option[^>]*value="(\d+)"[^>]*>\s*Windows', html)
    if not m:
        raise RuntimeError("não encontrei a edição do Windows 11 na página da Microsoft")
    return m.group(1)


def extrair_sha256_pagina(html: str, nome_idioma: str) -> str | None:
    """SHA256 oficial da tabela 'Verifique seu download' da página."""
    pos = html.find(nome_idioma)
    while pos != -1:
        trecho = html[pos:pos + 2000]
        m = re.search(r"\b([0-9a-fA-F]{64})\b", trecho)
        if m:
            return m.group(1).lower()
        pos = html.find(nome_idioma, pos + 1)
    return None


def _erros_ms(dados: dict) -> list[str]:
    erros = dados.get("Errors") or (dados.get("ValidationContainer") or {}).get("Errors") or []
    return [str(e.get("Value", "?")) for e in erros if isinstance(e, dict)]


def selecionar_sku(dados: dict, nome_idioma: str) -> str:
    erros = _erros_ms(dados)
    if erros:
        raise RuntimeError("a Microsoft recusou a consulta de idiomas: " + "; ".join(erros))
    candidatos = []
    for sku in dados.get("Skus") or []:
        idiomas = {str(sku.get("Language", "")), str(sku.get("LocalizedLanguage", ""))}
        if nome_idioma in idiomas or any(nome_idioma.split()[0] in i for i in idiomas):
            candidatos.append(sku)
    if not candidatos:
        raise RuntimeError(f"idioma {nome_idioma} não encontrado na lista da Microsoft")
    for sku in candidatos:  # prefere x64 quando o nome do arquivo indica
        if "x64" in str(sku.get("FriendlyFileName", "")).lower():
            return str(sku["Id"])
    return str(candidatos[0]["Id"])


def selecionar_link_x64(dados: dict) -> str:
    erros = _erros_ms(dados)
    if erros:
        raise RuntimeError("a Microsoft recusou o link de download: " + "; ".join(erros))
    opcoes = dados.get("ProductDownloadOptions") or []
    for op in opcoes:
        uri = str(op.get("Uri", ""))
        if "x64" in uri.lower():
            return uri
    for op in opcoes:
        if op.get("DownloadType") == 1 and op.get("Uri"):
            return str(op["Uri"])
    raise RuntimeError("nenhum link x64 na resposta da Microsoft")


def resolver_link_windows11(idioma: str = "pt-BR") -> dict:
    """Resolve o link oficial temporário da ISO do Windows 11 (x64)."""
    if idioma not in IDIOMAS_MS:
        raise ValueError(f"idioma não suportado: {idioma} (use pt-BR ou en-US)")
    locale_url, nome_idioma = IDIOMAS_MS[idioma]
    pagina = f"https://www.microsoft.com/{locale_url}/software-download/windows11"
    sid = str(uuid.uuid4())

    html = _ms_get(pagina)
    peid = extrair_product_edition_id(html)
    sha256 = extrair_sha256_pagina(html, nome_idioma)

    _ms_get(f"https://vlscppe.microsoft.com/tags?org_id=y6jn8c31&session_id={sid}")

    # Desafio ov-df: lê token + ticks do servidor e devolve com a hora local.
    ov = _ms_get(
        f"https://ov-df.microsoft.com/mdt.js?instanceId={MS_OVDF_INSTANCE}"
        f"&PageId=si&session_id={sid}")
    mw = re.search(r"[?&]w=([A-Fa-f0-9]+)", ov)
    mrt = re.search(r'rticks="\+?(\d+)', ov) or re.search(r"rticks=(\d+)", ov)
    if not (mw and mrt):
        raise RuntimeError("desafio ov-df da Microsoft não retornou os dados esperados")
    _ms_get(
        f"https://ov-df.microsoft.com/?session_id={sid}&CustomerId={MS_OVDF_INSTANCE}"
        f"&PageId=si&w={mw.group(1)}&mdt={int(time.time() * 1000)}&rticks={mrt.group(1)}")

    q = urllib.parse.urlencode({
        "profile": MS_PROFILE, "ProductEditionId": peid, "SKU": "undefined",
        "friendlyFileName": "undefined", "Locale": idioma, "sessionID": sid,
    })
    dados_sku = json.loads(_ms_get(f"{MS_API}/getskuinformationbyproductedition?{q}", referer=pagina))
    sku = selecionar_sku(dados_sku, nome_idioma)

    q2 = urllib.parse.urlencode({
        "profile": MS_PROFILE, "productEditionId": "undefined", "SKU": sku,
        "friendlyFileName": "undefined", "Locale": idioma, "sessionID": sid,
    })
    dados_link = json.loads(_ms_get(f"{MS_API}/GetProductDownloadLinksBySku?{q2}", referer=pagina))
    link = selecionar_link_x64(dados_link)
    nome = Path(urllib.parse.urlparse(link).path).name or "windows11.iso"
    return {"link": link, "sku": sku, "product_edition_id": peid,
            "sha256": sha256, "nome_oficial": nome, "idioma": idioma}


def baixar_windows(destino: str | Path = "windows11.iso", idioma: str = "pt-BR",
                   somente_link: bool = False, confirmar=None) -> dict:
    """Baixa a ISO oficial do Windows 11 da Microsoft (com retomada)."""
    destino = Path(destino)
    info = resolver_link_windows11(idioma)
    if somente_link:
        return {**info, "destino": str(destino), "baixado": False}
    if destino.exists() and destino.stat().st_size > 4_000_000_000:
        return {**info, "destino": str(destino), "baixado": False,
                "detalhe": "a ISO já existe neste caminho; download pulado"}
    livre = shutil.disk_usage(destino.parent if str(destino.parent) else ".").free
    if livre < 9_000_000_000:
        raise RuntimeError(
            f"espaço livre insuficiente para a ISO (~7 GB): {livre / 1e9:.1f} GB livres")
    if confirmar is not None and not confirmar(
            f"Baixar a ISO oficial do Windows 11 ({info['nome_oficial']}, ~7 GB) "
            f"da Microsoft para {destino}?"):
        return {**info, "destino": str(destino), "baixado": False,
                "detalhe": "download cancelado pelo usuário"}
    parcial = destino.with_suffix(destino.suffix + ".part")
    cabecalhos = {"User-Agent": MS_UA}
    modo = "wb"
    ja = 0
    if parcial.exists():
        ja = parcial.stat().st_size
        cabecalhos["Range"] = f"bytes={ja}-"
        modo = "ab"
    pedido = urllib.request.Request(info["link"], headers=cabecalhos)
    sha = hashlib.sha256()
    if modo == "ab" and ja:
        with parcial.open("rb") as f:
            for bloco in iter(lambda: f.read(1 << 20), b""):
                sha.update(bloco)
    with urllib.request.urlopen(pedido, timeout=120) as resp:
        total = ja + int(resp.headers.get("Content-Length") or 0)
        baixado = ja
        with parcial.open(modo) as f:
            while True:
                bloco = resp.read(1 << 20)
                if not bloco:
                    break
                f.write(bloco)
                sha.update(bloco)
                baixado += len(bloco)
                if total:
                    print(f"\r  Baixando: {baixado / 1e9:.2f} / {total / 1e9:.2f} GB "
                          f"({baixado * 100 // total}%)", end="", flush=True)
    print()
    if info.get("sha256") and sha.hexdigest() != info["sha256"]:
        raise RuntimeError(
            "o SHA256 baixado não confere com o oficial da Microsoft; "
            f"apague {parcial} e tente de novo")
    parcial.replace(destino)
    return {**info, "destino": str(destino), "baixado": True,
            "sha256_conferido": bool(info.get("sha256")),
            "tamanho_bytes": destino.stat().st_size}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _confirmar_terminal(mensagem: str) -> bool:
    try:
        resp = input(f"{mensagem} [s/N] ").strip().lower()
        return resp in ("s", "sim", "y", "yes")
    except EOFError:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="apolo_vps.py", description=APP_NOME)
    parser.add_argument("--versao", action="version", version=f"{APP_NOME} v{VERSAO}")
    sub = parser.add_subparsers(dest="comando")

    g = sub.add_parser("gerar", help="Gera a pasta da VPS com tudo (disco 2 TB + pacote Windows App)")
    g.add_argument("--pasta", default="minha-vps-win11")
    g.add_argument("--nome", default=NOME_PADRAO)
    g.add_argument("--ram", default=None, help="ex.: 8G (padrão: detectado, mín. 4G)")
    g.add_argument("--vcpus", type=int, default=VCPU_PADRAO)
    g.add_argument("--disco", default=DISCO_PADRAO, help="padrão: 2T")
    g.add_argument("--porta-rdp", type=int, default=PORTA_RDP_PADRAO)
    g.add_argument("--usuario", default=USUARIO_PADRAO)
    g.add_argument("--senha", default=None, help="padrão: senha forte gerada automaticamente")
    g.add_argument("--chave-windows", default=None, help="sua chave do Windows 11 Pro (opcional)")
    g.add_argument("--iso", default=None, help="caminho da ISO oficial do Windows 11")
    g.add_argument("--virtio-iso", default=None, help="caminho da ISO virtio-win")
    g.add_argument("--baixar-virtio", action="store_true", help="baixa o virtio-win oficial (pede confirmação)")
    g.add_argument("--rede", choices=REDES, default="local",
                   help="local (só este PC) | rede-local (LAN) | tailscale (recomendado p/ fora) | publico")
    g.add_argument("--host-endereco", default=None, help="endereço que o Windows App vai usar (ex.: IP Tailscale)")
    g.add_argument("--sem-disco", action="store_true", help="não cria o disco.qcow2 (testes)")

    for nome_cmd, ajuda in (("iniciar", "Inicia a VPS"), ("parar", "Para a VPS"),
                            ("status", "Mostra o estado da VPS")):
        p = sub.add_parser(nome_cmd, help=ajuda)
        p.add_argument("--pasta", default="minha-vps-win11")
        if nome_cmd == "iniciar":
            p.add_argument("--instalar", action="store_true", help="primeira instalação (com ISOs e tela)")
        if nome_cmd == "parar":
            p.add_argument("--forcar", action="store_true")

    s = sub.add_parser("snapshot", help="Snapshots do disco (qemu-img snapshot)")
    s.add_argument("acao", choices=("criar", "listar", "aplicar", "apagar"))
    s.add_argument("nome", nargs="?", default=None)
    s.add_argument("--pasta", default="minha-vps-win11")

    bw = sub.add_parser("baixar-windows",
                        help="Baixa a ISO oficial do Windows 11 (inclui a edição Pro) da Microsoft")
    bw.add_argument("--destino", default="windows11.iso", help="padrão: windows11.iso")
    bw.add_argument("--idioma", choices=tuple(IDIOMAS_MS), default="pt-BR")
    bw.add_argument("--somente-link", action="store_true",
                    help="só resolve e mostra o link oficial (válido por ~24 h)")
    bw.add_argument("--sim", action="store_true", help="não pede confirmação do download")

    sub.add_parser("verificar", help="Verifica QEMU/swtpm/OVMF/RAM/espaço do host")
    sub.add_parser("gui", help="Abre a interface gráfica")

    args = parser.parse_args(argv)

    try:
        if args.comando == "gerar":
            cfg = montar_config(
                nome=args.nome,
                ram_mb=parse_ram_mb(args.ram) if args.ram else None,
                vcpus=args.vcpus, disco=args.disco, porta_rdp=args.porta_rdp,
                usuario=args.usuario, senha=args.senha,
                chave_windows=args.chave_windows, iso=args.iso,
                virtio_iso=args.virtio_iso, rede=args.rede,
                host_endereco=args.host_endereco,
            )
            resultado = gerar(Path(args.pasta), cfg, sem_disco=args.sem_disco,
                              baixar_virtio=args.baixar_virtio,
                              confirmar=_confirmar_terminal)
            print(f"✔ VPS gerada em {resultado['pasta']}")
            print(f"  Arquivos: {', '.join(resultado['arquivos'])}")
            print(f"  Windows App → Nome do PC: {resultado['endereco_rdp']} · usuário {resultado['usuario']}")
            print("  Senha: campo 'senha' do config.json (guarde bem, é a sua chave).")
            for aviso in resultado["avisos"]:
                print(f"  ⚠ {aviso}")
            print("\nPróximos passos:")
            print("  1) python3 apolo_vps.py verificar")
            print("  2) Baixe a ISO oficial do Windows 11: python3 apolo_vps.py baixar-windows")
            print(f"  3) python3 apolo_vps.py iniciar --pasta {args.pasta} --instalar")
            print(f"  4) Depois: python3 apolo_vps.py iniciar --pasta {args.pasta}")
            print("  5) Conecte pelo Windows App (veja CONEXAO-WINDOWS-APP.txt na pasta da VPS).")
            return 0

        if args.comando == "baixar-windows":
            resultado = baixar_windows(
                destino=args.destino, idioma=args.idioma,
                somente_link=args.somente_link,
                confirmar=None if args.sim else _confirmar_terminal)
            if args.somente_link:
                print(f"Link oficial da ISO ({resultado['nome_oficial']}, válido por ~24 h):")
                print(resultado["link"])
                return 0
            if resultado.get("baixado"):
                print(f"✔ ISO oficial baixada: {resultado['destino']} "
                      f"({resultado['tamanho_bytes'] / 1e9:.2f} GB"
                      f"{', SHA256 oficial conferido' if resultado.get('sha256_conferido') else ''})")
                print("O resto é com o Apolo VPS:")
                print(f"  python3 apolo_vps.py gerar --pasta minha-vps-win11 "
                      f"--iso {resultado['destino']} --baixar-virtio")
                print("  python3 apolo_vps.py iniciar --pasta minha-vps-win11 --instalar")
            else:
                print(resultado.get("detalhe", "download não realizado"))
            return 0

        if args.comando == "verificar":
            imprimir_verificacao(verificar())
            return 0

        if args.comando == "iniciar":
            return iniciar(Path(args.pasta), instalar=args.instalar)

        if args.comando == "parar":
            print(parar(Path(args.pasta), forcar=args.forcar)["detalhe"])
            return 0

        if args.comando == "status":
            print(json.dumps(status(Path(args.pasta)), ensure_ascii=False, indent=2))
            return 0

        if args.comando == "snapshot":
            print(json.dumps(snapshot(Path(args.pasta), args.acao, args.nome),
                             ensure_ascii=False, indent=2))
            return 0

        if args.comando == "gui":
            return gui()

        # Sem argumentos: GUI se houver display; senão, ajuda.
        if os.environ.get("DISPLAY") or sistema_atual() in ("windows", "darwin"):
            return gui()
        parser.print_help()
        return 0
    except (ValueError, FileNotFoundError, RuntimeError) as e:
        print(f"Erro: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
