# O que o Windows App pede — pesquisa detalhada

Este documento registra a pesquisa que orientou o Apolo VPS: o que o
**Windows App** (Microsoft) exige para conectar a um computador remoto, e
como cada exigência é atendida pela VPS gerada.

## 1. O que é o Windows App

O Windows App é o aplicativo oficial da Microsoft para conectar remotamente
a dispositivos e aplicativos do Windows a partir de:

- **Azure Virtual Desktop**, **Windows 365**, **Microsoft Dev Box**,
  **Serviços de Área de Trabalho Remota** e **computadores remotos** (PCs
  físicos ou virtuais, via RDP).

Plataformas do cliente: Windows, macOS, iOS/iPadOS, Android/ChromeOS,
navegador web e Meta Quest. A conexão a um **computador remoto** está
disponível em Windows, macOS, iOS/iPadOS, Android/ChromeOS e Meta Quest
(não no navegador).

Fonte: Microsoft Learn —
https://learn.microsoft.com/pt-br/windows-app/get-started-connect-devices-desktops-apps

### Pré-requisitos do cliente (aparelho de onde você conecta)

- Internet para baixar o Windows App (Microsoft Store, Mac App Store,
  App Store ou Google Play).
- Conectividade de rede com o PC remoto (mesma rede, VPN ou caminho seguro).
- A **conta de usuário do PC remoto** (usuário + senha). Para conectar a um
  computador remoto, você pode usar o app sem entrar com conta corporativa;
  conta Microsoft pessoal não serve para entrar no app em serviços
  corporativos (Azure/Windows 365), mas isso não impede adicionar um PC
  remoto com a conta local dele.
- Dispositivo com sistema suportado (ex.: Windows 10 1809+/Windows 11 no
  cliente Windows; versões recentes de macOS/iOS/Android nas lojas).

## 2. Requisitos do PC remoto (hospedeiro RDP)

Quem "hospeda" a conexão é o PC remoto — na nossa VPS, o Windows 11 dentro
do QEMU. Os requisitos documentados:

| # | Requisito | Por quê | Como a VPS atende |
|---|---|---|---|
| 1 | Windows 11 **Pro, Enterprise ou Education** (ou Windows Server) | A edição **Home** conecta em outros PCs, mas **não aceita** conexões de entrada | `autounattend.xml` instala o **Windows 11 Pro** |
| 2 | **Área de Trabalho Remota ativada** | Sem isso, o RDP recusa conexões | `pos-instalacao.ps1`: `fDenyTSConnections=0` + serviço TermService automático |
| 3 | PC **ligado e acordado** | PC desligado/dormindo/hibernando não aceita conexão | `powercfg`: suspensão e hibernação em **Nunca**; QEMU + systemd mantêm a VPS no ar |
| 4 | Conta **autorizada** | Administradores entram; outros usuários precisam estar no grupo Usuários da Área de Trabalho Remota | Conta local administradora criada e adicionada ao grupo RDP (SID `S-1-5-32-555`, independe do idioma) |
| 5 | **Senha** da conta | O RDP **não aceita PIN** do Windows Hello | Senha forte gerada (`secrets`), guardada no `config.json` local |
| 6 | **NLA** ativa (recomendado) | Autenticação antes de abrir a sessão — mais seguro | `UserAuthentication=1` no RDP-Tcp; `.rdp` com CredSSP |
| 7 | Firewall liberando RDP | RDP usa **TCP 3389** e **UDP 3389** (UDP melhora a fluidez) | Grupo Remote Desktop habilitado + regras `ApoloVPS-RDP-TCP/UDP` |
| 8 | Caminho de rede | RDP é ponto a ponto: o cliente precisa alcançar o PC | QEMU `hostfwd` da porta do host → 3389 da VPS; modos local/LAN/Tailscale |
| 9 | Nome/IP do PC conhecido | É o campo "Nome do PC" do app | Endereço pronto em `CONEXAO-WINDOWS-APP.*` e no `.rdp` |
| 10 | Rede privada + descoberta (facilita) | Ajuda a encontrar o PC pelo nome na rede local | Perfil de rede Privado + descoberta de rede ativada |

Fontes: Microsoft Learn (Windows App e Área de Trabalho Remota) e guias de
RDP verificados — TechDows
(https://techdows.com/how-to-connect-to-a-remote-pc-on-windows-11.html) e
VpsShell (https://www.vpsshell.com/kb/remote-desktop-mac-windows/).

## 3. O que você digita no Windows App (por plataforma)

| Plataforma | Caminho para adicionar | Botão final |
|---|---|---|
| Windows | **Dispositivos** → **+** → **Adicionar PC** | Adicionar / Adicionar e conectar |
| macOS | **Dispositivos** → **+** → **Adicionar PC** | Adicionar |
| iPhone/iPad | **+** → **PC** | Salvar |
| Android | **+** → **Conexão de PC** | Salvar |

Campos pedidos:

- **Nome do PC**: nome do computador ou `IP:porta` (na VPS: ex.
  `100.64.0.10:3389` no Tailscale, ou `127.0.0.1:3389` no mesmo PC).
- **Conta de usuário**: usuário e senha do PC remoto. Conta local deve ser
  digitada como `.\usuario` (ou `NOME-DO-PC\usuario`); conta Microsoft como
  o e-mail dela. Na VPS usamos conta local: `.\usuario`.
- **Nome amigável** (opcional): ex. `VPS-WIN11`.
- **Gateway**: nenhum para conexão direta/VPN — deixe vazio.

Alternativa: abrir/importar um arquivo **`.rdp`** (a VPS gera o
`VPS-WIN11.rdp` com endereço, usuário, NLA, área de transferência,
impressoras e unidades redirecionadas).

## 4. Acesso de fora de casa

Instalar o Windows App **não** torna um PC caseiro alcançável pela internet.
Fora da rede local é preciso um caminho seguro:

- **VPN (recomendado)**: Tailscale, WireGuard etc. O aparelho passa a
  "estar" na rede do host e usa o IP da VPN. O Apolo VPS tem modo
  `--rede tailscale` e guia passo a passo.
- **Gateway de Área de Trabalho Remota / relay gerenciado**: caminho
  corporativo.
- **Porta encaminhada no roteador (3389 aberta)**: funciona, mas expõe o
  RDP a ataques constantes — **não recomendamos**; o modo `publico` do app
  avisa isso em destaque.

## 5. Requisitos do Windows 11 no QEMU (lado do host)

Para o instalador do Windows 11 aceitar a máquina virtual, sem nenhum
bypass, a VM precisa de:

- **UEFI com Secure Boot**: firmware OVMF (variante `secboot`/`.ms`),
  máquina `q35` com `smm=on` e pflash seguro.
- **TPM 2.0**: emulado com `swtpm` (socket Unix no Linux/macOS; TCP no
  Windows) apresentado como `tpm-tis`.
- **ISO oficial do Windows 11** da Microsoft.
- **Drivers virtio-win** (Fedora) para disco/rede virtio e QEMU Guest Agent.
- Mínimo do Windows 11: 4 GB RAM, 2 vCPUs, 64 GB de disco
  (recomendado: 8 GB, 4 vCPUs; nosso disco virtual é de 2 TB esparso).

Fontes: ComputingForGeeks
(https://computingforgeeks.com/enable-tpm-on-kvm-and-install-windows/),
VM.FYI (https://vm.fyi/en/docs/guides/kvm-windows-11) e Big Iron
(https://www.bigiron.cc/guides/windows-11-guests-on-libvirt-virtio-swtpm-and-ovmf).

## 6. Resumo: pedido × gerado

Tudo o que a seção 2 pede é gerado automaticamente pela VPS; ao usuário
restam apenas: instalar o Windows App (grátis), baixar a ISO oficial do
Windows 11 e, se quiser acesso externo, instalar o Tailscale nos dois
lados. A tabela completa, com os valores da sua VPS, sai em
`CONEXAO-WINDOWS-APP.md` dentro de cada pasta gerada.
