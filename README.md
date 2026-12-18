# ☀ Apolo VPS — Windows 11 no QEMU (2 TB) + Windows App

Aplicativo em **Python 3 (somente biblioteca padrão, sem `pip`)** que gera uma
**VPS com Windows 11** rodando no **QEMU** — disco virtual de **2 TB**, TPM 2.0 e
Secure Boot reais — e produz **tudo o que você precisa para conectar pelo
Windows App** (o aplicativo oficial da Microsoft): arquivo `.rdp` pronto,
campos preenchidos, guia por aparelho, acesso seguro via Tailscale e solução
de problemas.

> **Em uma frase:** você roda um comando, o app gera a VPS inteira; você
> instala o Windows uma vez (automático) e depois conecta do celular, tablet
> ou outro PC pelo Windows App — como se fosse um PC na nuvem, mas rodando no
> seu próprio computador/servidor.

---

## Como usar (5 passos)

```bash
# 1) Verifique se o host tem QEMU, swtpm e OVMF (nada é instalado sem você rodar)
python3 apolo_vps.py verificar

# 2) Baixe o Windows 11 Pro — ISO OFICIAL da Microsoft, com um comando
python3 apolo_vps.py baixar-windows

# 3) Gere a VPS (disco de 2 TB + pacote Windows App) — o resto é com o Apolo VPS
python3 apolo_vps.py gerar --pasta minha-vps-win11 --iso windows11.iso --baixar-virtio

# 4) Instale o Windows (automático: Pro, pt-BR, conta local, RDP ativado)
python3 apolo_vps.py iniciar --pasta minha-vps-win11 --instalar

# 5) Uso normal + conexão
python3 apolo_vps.py iniciar --pasta minha-vps-win11
#    Abra o Windows App e adicione o PC com os dados de
#    minha-vps-win11/CONEXAO-WINDOWS-APP.txt (ou abra o VPS-WIN11.rdp)
```

Tudo de uma vez (baixar + gerar + instalar):

```bash
python3 apolo_vps.py baixar-windows --sim && python3 apolo_vps.py gerar --pasta minha-vps-win11 --iso windows11.iso --baixar-virtio && python3 apolo_vps.py iniciar --pasta minha-vps-win11 --instalar
```

---

## Baixar o Windows 11 Pro (comando oficial)

```bash
python3 apolo_vps.py baixar-windows
```

Este comando baixa a **ISO oficial do Windows 11** direto dos servidores da
Microsoft (`software.download.prss.microsoft.com`), usando o mesmo serviço
público de download da página oficial — nenhum espelho de terceiros. A ISO é
a **multi-edição**, que inclui a edição **Pro**: é o Apolo VPS que instala a
edição Pro automaticamente (o `autounattend.xml` seleciona "Windows 11 Pro"),
então o resto da máquina virtual é com ele.

- Salva como `windows11.iso` (mude com `--destino CAMINHO`); idioma padrão
  pt-BR (`--idioma en-US` para inglês).
- O link temporário da Microsoft vale por **~24 h**; o download **retoma**
  de onde parou se cair, e o **SHA256 oficial** da página da Microsoft é
  conferido no fim.
- `python3 apolo_vps.py baixar-windows --somente-link` só mostra o link.
- A Microsoft pode recusar pedidos repetidos em sequência (bloqueio
  temporário de IP). Se acontecer, baixe pela página oficial
  https://www.microsoft.com/pt-br/software-download/windows11 e use a ISO
  com `--iso CAMINHO`.
- Baixar é grátis; ativar o Windows 11 Pro usa a **sua licença** (opcional
  na geração: `--chave-windows SUA-CHAVE`).

Sem argumentos, o app abre a **interface gráfica** (tkinter) quando há tela:
`python3 apolo_vps.py gui`.

### Comandos

| Comando | O que faz |
|---|---|
| `baixar-windows` | Baixa a ISO oficial do Windows 11 (inclui a edição Pro) da Microsoft, com retomada e SHA256 |
| `gerar` | Cria a pasta da VPS completa (disco 2 TB, instalação automática, scripts, `.rdp`, guias) |
| `iniciar [--instalar]` | Liga a VPS (`--instalar` na primeira vez, com ISOs e tela) |
| `parar [--forcar]` | Desliga o Windows com segurança (QMP `system_powerdown`) |
| `status` | Mostra se está rodando, endereço RDP e tamanhos do disco |
| `snapshot criar\|listar\|aplicar\|apagar` | Snapshots do disco (`qemu-img snapshot`) |
| `verificar` | Checa QEMU/swtpm/OVMF/aceleração/RAM/espaço e mostra como instalar o que falta |
| `gui` | Interface gráfica |

Opções úteis do `gerar`: `--ram 8G`, `--vcpus 4`, `--porta-rdp 3390`,
`--usuario maria`, `--rede tailscale`, `--host-endereco 100.x.y.z`,
`--iso caminho`, `--virtio-iso caminho`, `--baixar-virtio`,
`--chave-windows SUA-CHAVE`, `--disco 2T` (padrão).

---

## O que o Windows App pede × o que este app gera

Pesquisa feita na documentação da Microsoft e em guias de RDP (fontes no fim).
O Windows App conecta a um **computador remoto** via RDP no Windows, macOS,
iOS/iPadOS, Android/ChromeOS e Meta Quest. Para a conexão funcionar, o PC
remoto precisa cumprir uma lista — e o Apolo VPS gera cada item:

| O Windows App / RDP pede | Como o Apolo VPS atende |
|---|---|
| Windows 11 **Pro**, Enterprise ou Education no PC remoto (a edição **Home não aceita** conexões de entrada) | A instalação automática instala o **Windows 11 Pro** (`autounattend.xml`) |
| Área de Trabalho Remota **ativada** | `pos-instalacao.ps1` ativa no primeiro logon (`fDenyTSConnections=0`) |
| PC **ligado e acordado** (suspensão/hibernação desligadas) | `powercfg` põe suspensão/hibernação em **Nunca**; serviço systemd mantém a VPS no ar |
| Conta **autorizada** (administrador ou grupo Usuários da Área de Trabalho Remota) | Conta local administradora criada e adicionada ao grupo RDP (SID `S-1-5-32-555`) |
| **Senha** da conta (PIN do Windows Hello **não** serve no RDP) | Senha forte gerada com `secrets`, guardada só no `config.json` local (permissão restrita) |
| **NLA** (Autenticação em Nível de Rede) ativa | Mantida ativa no Windows; o `.rdp` usa CredSSP |
| Firewall liberando **TCP 3389 e UDP 3389** | Grupo Remote Desktop + regras próprias liberadas na pós-instalação |
| Caminho de rede (mesma rede, VPN ou porta encaminhada) | QEMU encaminha a porta do host (padrão 3389) para a VPS; modos `local`, `rede-local`, `tailscale`, `publico` |
| Nome do PC / endereço, conta e gateway no app | `CONEXAO-WINDOWS-APP.md/.txt` com **todos os campos preenchidos** + `VPS-WIN11.rdp` pronto |
| Acesso de fora de casa **com segurança** | Guia **Tailscale** incluído — não exponha a 3389 na internet |

No Windows App, o caminho é: **Dispositivos → + → Adicionar PC** (macOS/Windows),
**+ → Conexão de PC** (Android) ou **+ → PC** (iOS). Detalhes em
[`docs/WINDOWS-APP-REQUISITOS.md`](docs/WINDOWS-APP-REQUISITOS.md) e no guia
gerado em cada VPS.

---

## Requisitos do host

| Item | Mínimo (Windows 11) | Recomendado |
|---|---|---|
| RAM para a VPS | 4 GB | 8 GB (padrão detectado) |
| vCPUs | 2 | 4 |
| Disco | 64 GB livres p/ começar | o disco virtual é de **2 TB esparso** (ver abaixo) |
| Software | QEMU, `qemu-img`, `swtpm`, OVMF (UEFI + Secure Boot) | + Tailscale p/ acesso externo |
| Aceleração | KVM (Linux), HVF (macOS) ou WHPX (Windows) | KVM em host Linux é o caminho principal |

Instale o que falta com o comando que o `verificar` mostra, por exemplo:

```bash
sudo apt install -y qemu-system-x86 qemu-utils ovmf swtpm swtpm-tools   # Debian/Ubuntu
sudo dnf install -y qemu-kvm qemu-img edk2-ovmf swtpm swtpm-tools       # Fedora/RHEL
sudo pacman -S qemu-full edk2-ovmf swtpm                                 # Arch
brew install qemu swtpm                                                  # macOS
winget install SoftwareFreedomConservancy.QEMU                           # Windows*
```

\* No host Windows, o QEMU não traz o `swtpm` embutido; o `iniciar-vps.ps1`
explica as opções honestas (host Linux recomendado, ou `swtpm` via MSYS2).
**Não usamos nenhum truque para pular TPM/Secure Boot** — eles são reais
(`swtpm` + OVMF com Secure Boot, máquina `q35,smm=on`).

### O disco de 2 TB é esparso

`qemu-img create -f qcow2 disco.qcow2 2T` cria um disco **virtual** de 2 TB
que ocupa no host só o que o Windows realmente usa, crescendo conforme você
instala coisas. Você **não** precisa de 2 TB livres para começar — mas o
Windows e suas atualizações precisam de dezenas de GB livres, e o app avisa
se o espaço estiver baixo.

---

## Licenciamento (honesto)

- O Windows 11 é da Microsoft. Baixe a **ISO oficial** e use uma **licença
  válida sua** (campo opcional `--chave-windows`). Este app **não** ativa o
  Windows, não usa chaves de terceiros e não contorna exigências da Microsoft.
- Sem chave, o Windows instala e pede ativação depois, como a Microsoft prevê.
- Drivers **virtio-win** são do projeto Fedora (download oficial, com sua
  confirmação, via `--baixar-virtio`).

## Segurança

- **Não exponha a porta 3389 na internet.** Para conectar de fora, use o
  **Tailscale** (VPN gratuita): `--rede tailscale`. O modo padrão `local`
  escuta só em `127.0.0.1`; o modo `publico` existe, mas vem com aviso grande.
- A senha gerada fica **só** no `config.json` da pasta da VPS (permissão
  `0600` no Linux/macOS). Guarde esse arquivo como uma chave e não o envie
  para ninguém. O `autounattend.xml` também contém a senha (é assim que a
  instalação automática funciona) — proteja a pasta inteira.
- NLA fica ativa; o logon automático usado na instalação é desligado ao final.

---

## O que é gerado em cada VPS

```
minha-vps-win11/
├── disco.qcow2            # disco de 2 TB (qcow2 esparso)
├── config.json            # configuração + senha (proteja!)
├── autounattend.xml       # instalação automática (Pro, pt-BR)
├── autounattend.iso       # o mesmo em ISO (anexada na instalação)
├── pos-instalacao.ps1     # ativa RDP, firewall, energia, drivers, guest agent
├── setupcomplete.cmd      # reexecuta a pós-instalação se precisar
├── iniciar-vps.sh         # Linux/KVM (principal)
├── iniciar-vps-macos.sh   # macOS/HVF
├── iniciar-vps.ps1/.bat   # Windows/WHPX
├── parar-vps.sh           # desliga o Windows com segurança (QMP)
├── apolo-vps.service      # systemd: VPS sobe com o servidor Linux
├── VPS-WIN11.rdp          # conexão pronta p/ Windows App/RDP
├── CONEXAO-WINDOWS-APP.md # guia completo (campos, passos, Tailscale, problemas)
├── CONEXAO-WINDOWS-APP.txt# o mesmo em texto simples
├── LEIA-ME-DA-VPS.txt     # resumo da pasta
└── qemu-comando.txt       # comandos QEMU usados (transparência)
```

## Estrutura do repositório

```
apolo_vps.py                  # o aplicativo (CLI + GUI, só stdlib)
tests/test_apolo_vps.py       # testes (unittest)
docs/WINDOWS-APP-REQUISITOS.md# pesquisa detalhada do Windows App
assets/icone.svg              # ícone do projeto
COMECE-AQUI.txt               # primeiros passos em texto simples
.github/workflows/testes.yml  # CI: unittest em Linux/Windows/macOS
```

## Testes

```bash
python3 -m unittest discover -s tests -v
```

Os testes geram uma VPS completa em pasta temporária (`--sem-disco`) e
validam: arquivos gerados, XML do `autounattend` (parse + Pro/pt-BR/usuário),
ISO Joliet, comandos QEMU (2T, TPM, OVMF, hostfwd), `.rdp`, pós-instalação,
senhas fortes e validações (ex.: RAM < 4 GB é rejeitada).

> **Limitação honesta:** os testes rodam **sem QEMU instalado** e validam a
> geração lógica. O boot real (instalar o Windows e conectar pelo Windows
> App) exige um host com QEMU + swtpm + OVMF e a ISO oficial do Windows 11 —
> é exatamente o passo 4 do "Como usar".

## Fontes da pesquisa

- Microsoft Learn — Windows App (conectar a dispositivos e desktops):
  https://learn.microsoft.com/pt-br/windows-app/get-started-connect-devices-desktops-apps
- Microsoft — Baixar o Windows 11 (ISO oficial):
  https://www.microsoft.com/pt-br/software-download/windows11
- Requisitos de Área de Trabalho Remota (edição Pro, NLA, firewall, conta):
  https://techdows.com/how-to-connect-to-a-remote-pc-on-windows-11.html
- Windows App no Mac / RDP (porta 3389 TCP/UDP, senha × PIN):
  https://www.vpsshell.com/kb/remote-desktop-mac-windows/
- Windows 11 no KVM/QEMU (TPM 2.0 com swtpm + OVMF Secure Boot):
  https://computingforgeeks.com/enable-tpm-on-kvm-and-install-windows/
  · https://vm.fyi/en/docs/guides/kvm-windows-11
  · https://www.bigiron.cc/guides/windows-11-guests-on-libvirt-virtio-swtpm-and-ovmf
- Drivers virtio-win (Fedora):
  https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/stable-virtio/virtio-win.iso
- Tailscale: https://tailscale.com/download

## Licença

MIT — veja [LICENSE](LICENSE). Projeto independente, sem afiliação com a
Microsoft. Windows e Windows App são marcas da Microsoft.
