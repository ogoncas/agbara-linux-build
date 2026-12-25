# -*- coding: utf-8 -*-
"""Backend do instalador do Agbara Linux.

Sem dependencia de GTK: tudo aqui e testavel em modo --dry-run.
Sistema de arquivos: somente btrfs (ESP em FAT32, exigido pelo UEFI).
"""

import dataclasses
import glob
import grp
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

import avatar

TARGET = "/target"
TOP_MNT = "/run/agbara-btrfs-top"
SQUASH_MNT = "/run/agbara-squashfs"
MAPPER_NAME = "cryptroot"
LOG_PATH = "/tmp/agbara-installer.log"

MIB = 1024 * 1024
GIB = 1024 * MIB
ESP_SIZE = 512 * MIB
BOOT_SIZE = 1 * GIB
BIOS_SIZE = 1 * MIB
MIN_ROOT = 16 * GIB          # minimo para a particao raiz
MIN_DISK = 20 * GIB          # minimo para apagar o disco inteiro

PARTTYPE_ESP = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
PARTTYPE_BIOS = "21686148-6449-6e6f-744e-656564454649"

SUBVOLUMES = [("@", "/"), ("@home", "/home"), ("@log", "/var/log"), ("@cache", "/var/cache")]
BASE_MOUNT_OPTS = "noatime,compress=zstd:3,space_cache=v2"

LIVE_PACKAGES = ["live-boot", "live-boot-initramfs-tools", "live-boot-doc", "live-config",
                 "live-config-systemd", "live-config-doc", "live-tools"]
USER_GROUPS = ["sudo", "audio", "video", "cdrom", "floppy", "plugdev", "netdev", "dip",
               "scanner", "bluetooth", "lpadmin"]


class InstallError(Exception):
    """Falha durante a instalacao (mensagem ja pronta para o usuario)."""


class LayoutError(Exception):
    """Disco/espaco livre inadequado para o modo escolhido."""


# ----------------------------------------------------------------------------
# Utilidades
# ----------------------------------------------------------------------------
def human_size(n: int) -> str:
    if n >= GIB:
        return "%.1f GiB" % (n / GIB)
    return "%d MiB" % round(n / MIB)


def is_uefi() -> bool:
    return os.path.isdir("/sys/firmware/efi")


def ram_bytes() -> int:
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return 0


def part_path(disk: str, number: int) -> str:
    """/dev/sda -> /dev/sda1 ; /dev/nvme0n1 -> /dev/nvme0n1p1."""
    sep = "p" if disk[-1].isdigit() else ""
    return "%s%s%d" % (disk, sep, number)


def align_up(n: int, a: int) -> int:
    return (n + a - 1) // a * a


# ----------------------------------------------------------------------------
# Validacao (pura)
# ----------------------------------------------------------------------------
USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,30}$")
HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")


def validate_fullname(name: str) -> Optional[str]:
    if not name.strip():
        return "Informe o seu nome."
    if any(c in name for c in ":,\n\r"):
        return "O nome não pode conter dois-pontos, vírgula ou quebra de linha."
    return None


def validate_username(user: str) -> Optional[str]:
    if not USERNAME_RE.match(user):
        return ("Nome de usuário inválido: use letras minúsculas, números, '-' e '_', "
                "começando por letra ou '_'.")
    try:
        entry = pwd.getpwnam(user)
        if entry.pw_uid < 1000 or user == "nobody":
            return "O nome '%s' é reservado pelo sistema." % user
    except KeyError:
        pass
    # useradd cria um grupo com o mesmo nome e falha se ele ja existir (users, audio, sudo...)
    try:
        if user == "nogroup" or grp.getgrnam(user).gr_gid < 1000:
            return "O nome '%s' já é usado por um grupo do sistema." % user
    except KeyError:
        pass
    return None


def validate_hostname(host: str) -> Optional[str]:
    if not HOSTNAME_RE.match(host):
        return "Nome do computador inválido: use letras, números e '-' (até 63 caracteres)."
    return None


def validate_password(pw: str, confirm: str) -> Optional[str]:
    if not pw:
        return "Defina uma senha para o usuário."
    if "\n" in pw or "\r" in pw:
        return "A senha não pode conter quebra de linha."
    if pw != confirm:
        return "As senhas não conferem."
    return None


def validate_passphrase(pw: str, confirm: str) -> Optional[str]:
    if len(pw) < 8:
        return "A senha de criptografia precisa ter pelo menos 8 caracteres."
    if pw != confirm:
        return "As senhas de criptografia não conferem."
    return None


def suggest_username(fullname: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", fullname).encode("ascii", "ignore").decode()
    first = (s.lower().split() or [""])[0]
    first = re.sub(r"[^a-z0-9_-]", "", first)
    if first and not re.match(r"[a-z_]", first[0]):
        first = "u" + first
    return first[:31]


# ----------------------------------------------------------------------------
# Regiao / teclado (leitura do sistema live)
# ----------------------------------------------------------------------------
def list_locales() -> List[str]:
    items = set()
    try:
        with open("/usr/share/i18n/SUPPORTED") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and line.endswith(" UTF-8"):
                    items.add(line.split()[0])
    except OSError:
        pass
    return sorted(items) or ["pt_BR.UTF-8", "en_US.UTF-8"]


def list_timezones() -> List[str]:
    zones = {"UTC"}
    try:
        with open("/usr/share/zoneinfo/zone1970.tab") as f:
            for line in f:
                if line.startswith("#") or not line.strip():
                    continue
                cols = line.rstrip("\n").split("\t")
                if len(cols) >= 3:
                    zones.add(cols[2])
    except OSError:
        zones.add("America/Sao_Paulo")
    return sorted(zones)


def parse_xkb_lst(text: str):
    """Retorna ({layout: descricao}, {layout: [(variante, descricao)]})."""
    layouts, variants, section = {}, {}, None
    for line in text.splitlines():
        if line.startswith("!"):
            section = line[1:].strip()
            continue
        if not line.strip():
            continue
        if section == "layout":
            m = re.match(r"^\s+(\S+)\s+(.*)$", line)
            if m:
                layouts[m.group(1)] = m.group(2).strip()
        elif section == "variant":
            m = re.match(r"^\s+(\S+)\s+(\S+):\s+(.*)$", line)
            if m:
                variants.setdefault(m.group(2), []).append((m.group(1), m.group(3).strip()))
    return layouts, variants


def load_keyboards():
    try:
        with open("/usr/share/X11/xkb/rules/base.lst", encoding="utf-8", errors="replace") as f:
            layouts, variants = parse_xkb_lst(f.read())
    except OSError:
        layouts, variants = {}, {}
    if not layouts:
        layouts = {"br": "Portuguese (Brazil)", "us": "English (US)"}
    return layouts, variants


def current_timezone() -> str:
    try:
        with open("/etc/timezone") as f:
            tz = f.read().strip()
            if tz:
                return tz
    except OSError:
        pass
    try:
        link = os.readlink("/etc/localtime")
        if "zoneinfo/" in link:
            return link.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return "America/Sao_Paulo"


def current_keyboard() -> Tuple[str, str]:
    layout, variant = "br", ""
    try:
        with open("/etc/default/keyboard") as f:
            for line in f:
                m = re.match(r'^XKBLAYOUT="?([^"\n]*)"?', line)
                if m and m.group(1):
                    layout = m.group(1).split(",")[0]
                m = re.match(r'^XKBVARIANT="?([^"\n]*)"?', line)
                if m:
                    variant = m.group(1).split(",")[0]
    except OSError:
        pass
    return layout, variant


def current_locale() -> str:
    lang = os.environ.get("LANG", "")
    if lang and lang != "C" and "." in lang:
        return lang
    try:
        with open("/etc/default/locale") as f:
            for line in f:
                m = re.match(r'^LANG="?([^"\n]+)"?', line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return "pt_BR.UTF-8"


# ----------------------------------------------------------------------------
# Discos
# ----------------------------------------------------------------------------
@dataclass
class Part:
    path: str
    size: int
    fstype: str = ""
    label: str = ""
    parttype: str = ""
    partlabel: str = ""
    mountpoints: List[str] = field(default_factory=list)


@dataclass
class Disk:
    path: str
    size: int
    model: str = ""
    tran: str = ""
    rotational: bool = False
    removable: bool = False
    readonly: bool = False
    pttype: str = ""
    parts: List[Part] = field(default_factory=list)
    is_live: bool = False
    serial: str = ""

    def title(self) -> str:
        name = self.model.strip() or "Disco"
        return "%s (%s)" % (name, self.path)


def _truthy(v) -> bool:
    return v in (True, 1, "1", "true", "True")


def _mountpoints(node: dict) -> List[str]:
    mps = node.get("mountpoints")
    if mps is None:
        mps = [node.get("mountpoint")]
    return [m for m in mps if m]


def _collect_mounts(node: dict) -> List[str]:
    found = list(_mountpoints(node))
    for ch in node.get("children") or []:
        found.extend(_collect_mounts(ch))
    return found


def parse_lsblk(data: dict) -> List[Disk]:
    disks = []
    for dev in data.get("blockdevices", []):
        if dev.get("type") != "disk":
            continue
        path = dev.get("path") or dev.get("name") or ""
        if re.match(r"^/dev/(loop|zram|ram|sr|fd|nbd)", path):
            continue
        d = Disk(path=path, size=int(dev.get("size") or 0),
                 model=" ".join(filter(None, [(dev.get("vendor") or "").strip(),
                                              (dev.get("model") or "").strip()])),
                 tran=dev.get("tran") or "",
                 rotational=_truthy(dev.get("rota")),
                 removable=_truthy(dev.get("rm")),
                 readonly=_truthy(dev.get("ro")),
                 pttype=dev.get("pttype") or "",
                 serial=(dev.get("serial") or "").strip())
        for ch in dev.get("children") or []:
            if ch.get("type") != "part":
                continue
            d.parts.append(Part(path=ch.get("path") or ch.get("name"),
                                size=int(ch.get("size") or 0),
                                fstype=ch.get("fstype") or "",
                                label=ch.get("label") or "",
                                parttype=(ch.get("parttype") or "").lower(),
                                partlabel=ch.get("partlabel") or "",
                                mountpoints=_collect_mounts(ch)))
        disks.append(d)
    return disks


LSBLK_COLS = "NAME,PATH,SIZE,MODEL,VENDOR,TYPE,RM,RO,ROTA,TRAN,PTTYPE,FSTYPE,LABEL,PARTTYPE,PARTLABEL,SERIAL"


def live_medium_disk() -> Optional[str]:
    """Disco que contem a midia de boot (pendrive/ISO), se houver."""
    for mp in ("/run/live/medium", "/lib/live/mount/medium", "/usr/lib/live/mount/medium"):
        try:
            src = subprocess.run(["findmnt", "-n", "-o", "SOURCE", mp], capture_output=True,
                                 text=True).stdout.strip().split("[")[0]
            if not src:
                continue
            parent = subprocess.run(["lsblk", "-no", "PKNAME", src], capture_output=True,
                                    text=True).stdout.split()
            return "/dev/" + parent[0] if parent else src
        except OSError:
            continue
    return None


def list_disks() -> List[Disk]:
    last_err = None
    data = None
    for cols in (LSBLK_COLS + ",MOUNTPOINTS", LSBLK_COLS + ",MOUNTPOINT"):
        p = subprocess.run(["lsblk", "-J", "-b", "-p", "-o", cols], capture_output=True, text=True)
        if p.returncode == 0:
            data = json.loads(p.stdout)
            break
        last_err = p.stderr
    if data is None:
        raise InstallError("Não foi possível listar os discos: %s" % last_err)
    disks = parse_lsblk(data)
    live = live_medium_disk()
    for d in disks:
        d.is_live = bool(live and d.path == live)
    return [d for d in disks if not d.readonly]


def check_disk_unchanged(planned: Disk, disks: List[Disk]) -> None:
    """Confere, logo antes de gravar, se o disco ainda e o que a pessoa escolheu."""
    now = next((d for d in disks if d.path == planned.path), None)
    if now is None:
        raise InstallError("O disco %s não foi encontrado (ou está somente leitura)." % planned.path)
    if now.is_live:
        raise InstallError("%s contém o pendrive/ISO de instalação." % planned.path)

    def signature(d: Disk):
        return (d.size, d.model, d.serial, sorted((p.path, p.size, p.parttype) for p in d.parts))

    if signature(now) != signature(planned):
        raise InstallError("O disco %s mudou desde que foi escolhido. Volte à tela de disco, clique em "
                           "\"Atualizar lista\" e confira a seleção." % planned.path)


@dataclass
class Geometry:
    table: str = "unknown"
    sector_size: int = 512
    free: List[Tuple[int, int]] = field(default_factory=list)   # (inicio, fim) em setores, inclusivo
    used_numbers: List[int] = field(default_factory=list)


def parse_parted(text: str) -> Geometry:
    g = Geometry()
    for raw in text.splitlines():
        line = raw.strip().rstrip(";")
        if not line or line == "BYT":
            continue
        f = line.split(":")
        if f[0].startswith("/dev/"):
            if len(f) >= 6:
                try:
                    g.sector_size = int(f[3])
                except ValueError:
                    pass
                g.table = f[5] or "unknown"
            continue
        if len(f) >= 5 and f[4] == "free":
            try:
                g.free.append((int(f[1].rstrip("s")), int(f[2].rstrip("s"))))
            except ValueError:
                pass
        elif len(f) >= 4 and f[0].isdigit():
            g.used_numbers.append(int(f[0]))
    return g


def probe_geometry(disk_path: str) -> Geometry:
    env = dict(os.environ, LC_ALL="C")
    cmd = ["parted", "-m", "-s", disk_path, "unit", "s", "print", "free"]
    if os.geteuid() != 0:
        cmd = ["sudo", "-n"] + cmd          # a interface roda como usuario comum
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return Geometry()
    return parse_parted(p.stdout)


# ----------------------------------------------------------------------------
# Layout de particoes
# ----------------------------------------------------------------------------
@dataclass
class PartSpec:
    number: int
    name: str
    start: str      # "0" ou setor
    end: str        # "+512M", "0" (resto) ou setor
    typecode: str


@dataclass
class DiskLayout:
    disk: str
    mode: str
    uefi: bool
    specs: List[PartSpec]
    esp: str
    esp_new: bool
    boot: str
    root: str
    bios: Optional[str] = None


def min_erase_size(swap_gib: int = 0) -> int:
    """Tamanho minimo do disco no modo "apagar", contando o arquivo de swap."""
    return MIN_DISK + swap_gib * GIB


def sgdisk_args(layout: DiskLayout) -> List[str]:
    args = ["sgdisk"]
    for s in layout.specs:
        args += ["-n", "%d:%s:%s" % (s.number, s.start, s.end),
                 "-t", "%d:%s" % (s.number, s.typecode),
                 "-c", "%d:%s" % (s.number, s.name)]
    return args + [layout.disk]


def make_erase_layout(disk_path: str, uefi: bool, encrypt: bool) -> DiskLayout:
    specs = [
        PartSpec(1, "bios_grub", "0", "+1M", "ef02"),
        PartSpec(2, "EFI", "0", "+512M", "ef00"),
        PartSpec(3, "agbara-boot", "0", "+1G", "8300"),
        PartSpec(4, "agbara-crypt" if encrypt else "agbara-root", "0", "0",
                 "8309" if encrypt else "8300"),
    ]
    return DiskLayout(disk=disk_path, mode="erase", uefi=uefi, specs=specs,
                      esp=part_path(disk_path, 2), esp_new=True,
                      boot=part_path(disk_path, 3), root=part_path(disk_path, 4),
                      bios=part_path(disk_path, 1))


def make_free_layout(disk: Disk, geo: Geometry, uefi: bool, encrypt: bool,
                     swap_gib: int = 0) -> DiskLayout:
    if geo.table != "gpt":
        raise LayoutError("Este modo exige um disco com tabela GPT (o disco tem '%s')." % geo.table)
    if not geo.free:
        raise LayoutError("O disco não tem espaço livre. Reduza uma partição antes (por exemplo, "
                          "pelo GParted ou pelo Windows).")
    region = max(geo.free, key=lambda r: r[1] - r[0])
    unit = MIB // geo.sector_size
    start = align_up(region[0], unit)
    end_max = ((region[1] + 1) // unit) * unit - 1

    esp_part = next((p for p in disk.parts if p.parttype == PARTTYPE_ESP), None)
    has_bios = any(p.parttype == PARTTYPE_BIOS for p in disk.parts)
    need_esp = uefi and esp_part is None
    need_bios = (not uefi) and not has_bios

    used = set(geo.used_numbers)

    def next_number() -> int:
        n = 1
        while n in used:
            n += 1
        used.add(n)
        return n

    specs: List[PartSpec] = []
    cursor = start

    def add(name: str, size_bytes: Optional[int], code: str) -> PartSpec:
        nonlocal cursor
        n = next_number()
        if size_bytes is None:
            last = end_max
        else:
            last = cursor + size_bytes // geo.sector_size - 1
        s = PartSpec(n, name, str(cursor), str(last), code)
        specs.append(s)
        cursor = last + 1
        return s

    bios = esp = None
    if need_bios:
        bios = add("bios_grub", BIOS_SIZE, "ef02")
    if need_esp:
        esp = add("EFI", ESP_SIZE, "ef00")
    boot = add("agbara-boot", BOOT_SIZE, "8300")
    min_root = MIN_ROOT + swap_gib * GIB      # o swap fica dentro da particao raiz
    if end_max - cursor + 1 < min_root // geo.sector_size:
        raise LayoutError("O maior espaço livre (%s) é pequeno demais. São necessários pelo menos "
                          "%s livres%s." % (human_size((region[1] - region[0] + 1) * geo.sector_size),
                                          human_size(min_root + BOOT_SIZE + ESP_SIZE + BIOS_SIZE),
                                          " (incluindo o swap)" if swap_gib else ""))
    root = add("agbara-crypt" if encrypt else "agbara-root", None, "8309" if encrypt else "8300")
    return DiskLayout(disk=disk.path, mode="free", uefi=uefi, specs=specs,
                      esp=part_path(disk.path, esp.number) if esp else (esp_part.path if esp_part else ""),
                      esp_new=need_esp,
                      boot=part_path(disk.path, boot.number),
                      root=part_path(disk.path, root.number),
                      bios=part_path(disk.path, bios.number) if bios else None)


# ----------------------------------------------------------------------------
# Plano da instalacao
# ----------------------------------------------------------------------------
@dataclass
class Plan:
    disk: Disk
    mode: str                       # "erase" | "free"
    uefi: bool
    encrypt: bool
    layout: DiskLayout
    locale: str
    timezone: str
    kb_layout: str
    kb_variant: str
    hostname: str
    username: str
    fullname: str
    swap_gib: int = 0
    rtc_local: bool = False
    avatar: str = ""                # foto pronta; vazio = iniciais
    passphrase: str = field(default="", repr=False)
    password: str = field(default="", repr=False)


def describe_plan(plan: Plan) -> List[Tuple[str, str]]:
    lay = plan.layout
    rows = [("Disco", "%s — %s" % (plan.disk.title(), human_size(plan.disk.size)))]
    if plan.mode == "erase":
        rows.append(("Modo", "Apagar o disco inteiro (tabela GPT nova)"))
    else:
        rows.append(("Modo", "Instalar no espaço livre (partições existentes preservadas)"))
    parts = []
    for s in lay.specs:
        parts.append("%s (%s)" % (s.name, part_path(plan.disk.path, s.number)))
    rows.append(("Partições novas", ", ".join(parts)))
    if plan.uefi and lay.esp and not lay.esp_new:
        rows.append(("Partição EFI", "reutilizando %s (sem formatar)" % lay.esp))
    rows.append(("Sistema de arquivos", "btrfs (subvolumes @, @home, @log, @cache%s), compressão zstd"
                 % (", @swap" if plan.swap_gib else "")))
    rows.append(("Criptografia", "LUKS2 na partição raiz" if plan.encrypt else "desligada"))
    rows.append(("Swap", "arquivo de %d GiB" % plan.swap_gib if plan.swap_gib else "sem swap"))
    rows.append(("Inicialização", "UEFI" if plan.uefi else "BIOS (legado)"))
    rows.append(("Idioma / fuso", "%s — %s" % (plan.locale, plan.timezone)))
    rows.append(("Teclado", plan.kb_layout + ("(%s)" % plan.kb_variant if plan.kb_variant else "")))
    rows.append(("Computador", plan.hostname))
    rows.append(("Usuário", "%s (%s)" % (plan.username, plan.fullname)))
    rows.append(("Foto de perfil", "escolhida" if plan.avatar else "iniciais do nome de usuário"))
    return rows


def plan_to_dict(plan: Plan) -> dict:
    """Plano -> dict JSON (inclui as senhas: so trafega por stdin ate o processo root)."""
    return dataclasses.asdict(plan)


def plan_from_dict(d: dict) -> Plan:
    dd = dict(d)
    disk = dict(dd["disk"])
    disk["parts"] = [Part(**p) for p in disk.get("parts", [])]
    lay = dict(dd["layout"])
    lay["specs"] = [PartSpec(**s) for s in lay["specs"]]
    dd["disk"], dd["layout"] = Disk(**disk), DiskLayout(**lay)
    return Plan(**dd)


def worker_main(stdin=None, stdout=None, dry_run: bool = False) -> int:
    """Processo auxiliar (root): le o plano (JSON, 1 linha) e instala.

    Protocolo na saida, 1 JSON por linha: {"log": ...} | {"progress": [f, texto]} |
    {"done": true} | {"error": mensagem}.  Se a interface fechar, a instalacao continua.
    """
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout

    def emit(obj) -> None:
        try:
            stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            stdout.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass

    try:
        plan = plan_from_dict(json.loads(stdin.readline()))
        runner = Runner(log_path=None if dry_run else LOG_PATH, dry_run=dry_run,
                        on_log=lambda line: emit({"log": line}))
        Installer(plan, runner, progress=lambda f, t: emit({"progress": [f, t]})).run()
        emit({"done": True})
        return 0
    except Exception as e:  # noqa: BLE001
        emit({"error": str(e) or e.__class__.__name__})
        return 1


# ----------------------------------------------------------------------------
# Arquivos de configuracao gerados (puros)
# ----------------------------------------------------------------------------
def fstab_text(root_uuid: str, boot_uuid: str, esp_uuid: Optional[str], opts: str,
               swap: bool) -> str:
    out = ["# /etc/fstab — gerado pelo instalador do Agbara Linux",
           "# <sistema de arquivos>  <ponto>  <tipo>  <opções>  <dump>  <pass>"]
    for name, mp in SUBVOLUMES:
        out.append("UUID=%s %s btrfs subvol=%s,%s 0 0" % (root_uuid, mp, name, opts))
    if swap:
        out.append("UUID=%s /swap btrfs subvol=@swap,noatime 0 0" % root_uuid)
        out.append("/swap/swapfile none swap defaults 0 0")
    out.append("UUID=%s /boot btrfs noatime 0 0" % boot_uuid)
    if esp_uuid:
        out.append("UUID=%s /boot/efi vfat umask=0077 0 2" % esp_uuid)
    return "\n".join(out) + "\n"


def crypttab_text(luks_uuid: str) -> str:
    return "# <alvo> <dispositivo> <chave> <opções>\n%s UUID=%s none luks,discard\n" % (
        MAPPER_NAME, luks_uuid)


def keyboard_default_text(layout: str, variant: str) -> str:
    return ('# KEYBOARD CONFIGURATION FILE\n'
            'XKBMODEL="pc105"\nXKBLAYOUT="%s"\nXKBVARIANT="%s"\nXKBOPTIONS=""\n\n'
            'BACKSPACE="guess"\n') % (layout, variant)


def xorg_keyboard_text(layout: str, variant: str) -> str:
    lines = ['Section "InputClass"', '        Identifier "system-keyboard"',
             '        MatchIsKeyboard "on"', '        Option "XkbLayout" "%s"' % layout,
             '        Option "XkbModel" "pc105"']
    if variant:
        lines.append('        Option "XkbVariant" "%s"' % variant)
    lines.append("EndSection")
    return "\n".join(lines) + "\n"


def hosts_text(hostname: str) -> str:
    return ("127.0.0.1\tlocalhost\n127.0.1.1\t%s\n\n::1\tlocalhost ip6-localhost ip6-loopback\n"
            "ff02::1\tip6-allnodes\nff02::2\tip6-allrouters\n") % hostname


def accountsservice_text(user: str) -> str:
    return "[User]\nIcon=/var/lib/AccountsService/icons/%s\nSystemAccount=false\n" % user


# ----------------------------------------------------------------------------
# Execucao de comandos
# ----------------------------------------------------------------------------
class Runner:
    """Executa comandos registrando tudo em log. Entradas via stdin NUNCA sao registradas."""

    def __init__(self, log_path: Optional[str] = LOG_PATH, dry_run: bool = False,
                 on_log: Optional[Callable[[str], None]] = None):
        self.dry_run = dry_run
        self.on_log = on_log
        self._fh = None
        if log_path:
            try:
                self._fh = open(log_path, "a", buffering=1, encoding="utf-8")
            except OSError:
                self._fh = None

    def log(self, msg: str) -> None:
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
        if self._fh:
            self._fh.write(line + "\n")
        if self.on_log:
            self.on_log(line)

    def _env(self, extra: Optional[dict] = None) -> dict:
        env = dict(os.environ)
        env["LC_ALL"] = "C"
        env["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        if extra:
            env.update(extra)
        return env

    def run(self, argv: List[str], input=None, check: bool = True, env: Optional[dict] = None,
            quiet: bool = False) -> str:
        shown = " ".join(shlex.quote(str(a)) for a in argv)
        self.log("$ " + shown + ("   [entrada via stdin omitida]" if input is not None else ""))
        if self.dry_run:
            return ""
        data = input.encode() if isinstance(input, str) else input
        try:
            p = subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               env=self._env(env))
        except FileNotFoundError:
            raise InstallError("Comando não encontrado: %s" % argv[0])
        out = p.stdout.decode("utf-8", "replace")
        if out.strip() and not quiet:
            self.log(out.rstrip()[-3000:])
        if check and p.returncode != 0:
            raise InstallError("Falha (código %d) ao executar: %s\n%s" %
                               (p.returncode, shown, out.strip()[-800:]))
        return out

    def chroot(self, argv: List[str], input=None, check: bool = True) -> str:
        return self.run(["chroot", TARGET] + argv, input=input, check=check,
                        env={"DEBIAN_FRONTEND": "noninteractive", "HOME": "/root"})

    def stream(self, argv: List[str], on_chunk: Callable[[str], None]) -> Tuple[int, List[str]]:
        """Executa com progresso em tempo real. Retorna (codigo, linhas de erro do stderr)."""
        shown = " ".join(shlex.quote(str(a)) for a in argv)
        self.log("$ " + shown)
        if self.dry_run:
            return 0, []
        try:
            with tempfile.TemporaryFile() as errf:
                p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=errf, env=self._env())
                buf = b""
                while True:
                    chunk = p.stdout.read1(4096) if hasattr(p.stdout, "read1") else p.stdout.read(4096)
                    if not chunk:
                        break
                    buf += chunk
                    parts = re.split(rb"[\r\n]", buf)
                    buf = parts.pop()
                    for part in parts:
                        text = part.decode("utf-8", "replace").strip()
                        if text:
                            on_chunk(text)
                rc = p.wait()
                p.stdout.close()
                errf.seek(0)
                errs = [l.strip() for l in errf.read().decode("utf-8", "replace").splitlines() if l.strip()]
        except FileNotFoundError:
            raise InstallError("Comando não encontrado: %s" % argv[0])
        for line in errs[:300]:
            self.log("stderr: " + line)
        if len(errs) > 300:
            self.log("stderr: … e mais %d linhas" % (len(errs) - 300))
        self.log("código de saída: %d" % rc)
        return rc, errs


def rsync_error_lines(errs: List[str]) -> List[str]:
    """Erros reais do rsync (sem a linha-resumo 'rsync error: ... (code N)')."""
    return [e for e in errs if not e.startswith("rsync error:") and not e.startswith("rsync warning:")]


def rsync_errors_are_hardlink_only(errs: List[str]) -> bool:
    """True se todos os erros sao 'link ... Invalid cross-device link'.

    O btrfs nao aceita hardlink entre subvolumes (/, /var/log, /var/cache...), mesmo no mesmo disco."""
    real = rsync_error_lines(errs)
    return bool(real) and all("cross-device link" in e for e in real)


# ----------------------------------------------------------------------------
# Instalador
# ----------------------------------------------------------------------------
def find_squashfs_root(runner: Runner) -> Tuple[str, bool]:
    """Retorna (diretorio com o sistema, montei_eu)."""
    for c in ("/run/live/rootfs/filesystem.squashfs", "/usr/lib/live/mount/rootfs/filesystem.squashfs",
              "/lib/live/mount/rootfs/filesystem.squashfs"):
        if os.path.isdir(os.path.join(c, "etc")):
            return c, False
    for base in ("/run/live/rootfs", "/usr/lib/live/mount/rootfs", "/lib/live/mount/rootfs"):
        for c in sorted(glob.glob(base + "/*")):
            if os.path.isdir(os.path.join(c, "etc")):
                return c, False
    for pat in ("/run/live/medium/live/filesystem.squashfs", "/lib/live/mount/medium/live/filesystem.squashfs",
                "/usr/lib/live/mount/medium/live/filesystem.squashfs", "/run/live/medium/live/*.squashfs"):
        for f in sorted(glob.glob(pat)):
            os.makedirs(SQUASH_MNT, exist_ok=True)
            runner.run(["mount", "-t", "squashfs", "-o", "ro,loop", f, SQUASH_MNT])
            return SQUASH_MNT, True
    raise InstallError("Não encontrei a imagem do sistema (filesystem.squashfs). "
                       "Inicie o computador pelo modo live a partir da ISO do Agbara Linux.")


class Installer:
    STEPS = [  # (rotulo, peso)
        ("Preparando o disco", 5),
        ("Formatando as partições", 4),
        ("Montando o sistema de arquivos", 2),
        ("Copiando os arquivos do sistema", 55),
        ("Configurando o sistema", 12),
        ("Removendo os componentes do modo live", 6),
        ("Gerando o initramfs", 8),
        ("Instalando o carregador de inicialização", 6),
        ("Finalizando", 2),
    ]

    def __init__(self, plan: Plan, runner: Runner,
                 progress: Callable[[float, str], None] = lambda f, t: None):
        self.plan = plan
        self.r = runner
        self.progress = progress
        self.dry = runner.dry_run
        self.root_fs_dev = ""          # dispositivo com o btrfs raiz (mapper se criptografado)
        self.luks_open = False
        self.mounted_target = False
        self.mounted_top = False
        self.squash_mounted = False
        self.bound = []
        self._base = 0.0
        self._weight = 0.0
        total = float(sum(w for _, w in self.STEPS))
        self._norm = [w / total for _, w in self.STEPS]

    # ---- progresso -----------------------------------------------------------
    def _sub(self, frac: float, text: str = "") -> None:
        frac = min(max(frac, 0.0), 1.0)
        self.progress(self._base + self._weight * frac, text)

    # ---- sistema de arquivos do alvo -------------------------------------------------
    def path(self, p: str) -> str:
        return TARGET + p

    def mkdir(self, p: str) -> None:
        self.r.log("mkdir -p " + p)
        if not self.dry:
            os.makedirs(p, exist_ok=True)

    def write(self, target_path: str, content: str, mode: int = 0o644) -> None:
        full = self.path(target_path)
        self.r.log("escrevendo %s" % target_path)
        if self.dry:
            return
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(full, mode)

    def ensure_line(self, target_path: str, line: str) -> None:
        """Acrescenta a linha se ainda nao existir (nao sobrescreve conffiles de pacotes)."""
        full = self.path(target_path)
        self.r.log("garantindo linha em %s: %s" % (target_path, line))
        if self.dry:
            return
        os.makedirs(os.path.dirname(full), exist_ok=True)
        lines = []
        try:
            with open(full, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError:
            pass
        if line not in [l.strip() for l in lines]:
            lines.append(line)
            with open(full, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")

    def uuid_of(self, dev: str) -> str:
        if self.dry:
            return "dry-run-uuid"
        self.r.run(["udevadm", "settle", "--timeout=30"], check=False, quiet=True)
        out = self.r.run(["blkid", "-p", "-s", "UUID", "-o", "value", dev], quiet=True).strip()
        if not out:
            raise InstallError("Não consegui ler o UUID de %s." % dev)
        return out

    # ---- execucao ----------------------------------------------------------------------
    def run(self) -> None:
        funcs = [self.step_partition, self.step_format, self.step_mount, self.step_copy,
                 self.step_configure, self.step_purge_live, self.step_initramfs,
                 self.step_bootloader, self.step_finish]
        self.r.log("=== Instalação iniciada: %s ===" % describe_plan(self.plan))
        try:
            self._precheck()
            done = 0.0
            for (label, _), weight, fn in zip(self.STEPS, self._norm, funcs):
                self._base, self._weight = done, weight
                self.progress(done, label)
                self.r.log("--- %s ---" % label)
                fn()
                done += weight
            self.progress(1.0, "Instalação concluída")
            self.r.log("=== Instalação concluída ===")
        except Exception as e:
            self.r.log("ERRO: %s" % e)
            if not isinstance(e, InstallError):
                self.r.log(traceback.format_exc())
            raise
        finally:
            self._cleanup()

    def _precheck(self) -> None:
        if self.dry:
            return
        if os.geteuid() != 0:
            raise InstallError("O instalador precisa rodar como root.")
        need = ["sgdisk", "wipefs", "mkfs.btrfs", "mkfs.fat", "btrfs", "rsync", "blkid", "mount",
                "umount", "chroot", "partprobe", "udevadm"]
        if self.plan.encrypt:
            need.append("cryptsetup")
        missing = [c for c in need if shutil.which(c) is None]
        if missing:
            raise InstallError("Ferramentas ausentes no sistema live: %s" % ", ".join(missing))
        if os.path.ismount(TARGET):
            raise InstallError("%s já está montado; reinicie o instalador." % TARGET)
        check_disk_unchanged(self.plan.disk, list_disks())

    # ---- 1) particionar -------------------------------------------------------------------
    def _release_disk(self) -> None:
        disk = self.plan.disk.path
        out = self.r.run(["lsblk", "-rnpo", "NAME,TYPE", disk], check=False, quiet=True) if not self.dry else ""
        entries = [l.split() for l in out.splitlines() if len(l.split()) == 2]
        for name, typ in reversed(entries):
            swaps = self.r.run(["swapon", "--noheadings", "--show=NAME"], check=False, quiet=True)
            if name in swaps.split():
                self.r.run(["swapoff", name], check=False)
            mps = self.r.run(["findmnt", "-rn", "-o", "TARGET", "-S", name], check=False, quiet=True)
            for mp in reversed(mps.split("\n")):
                if mp.strip():
                    self.r.run(["umount", "-R", mp.strip()], check=False)
            if typ == "crypt":
                self.r.run(["cryptsetup", "close", name], check=False)
            elif typ == "lvm":
                self.r.run(["lvchange", "-an", name], check=False)

    def _settle(self) -> None:
        self.r.run(["partprobe", self.plan.disk.path], check=False)
        self.r.run(["udevadm", "settle", "--timeout=30"], check=False)
        if self.dry:
            return
        for spec in self.plan.layout.specs:
            node = part_path(self.plan.disk.path, spec.number)
            for _ in range(75):
                if os.path.exists(node):
                    break
                time.sleep(0.2)
            else:
                raise InstallError("A partição %s não apareceu após o particionamento." % node)

    def step_partition(self) -> None:
        lay, disk = self.plan.layout, self.plan.disk
        self._release_disk()
        if lay.mode == "erase":
            for p in disk.parts:
                self.r.run(["wipefs", "-a", p.path], check=False)
            self.r.run(["wipefs", "-a", disk.path], check=False)
            self.r.run(["sgdisk", "--zap-all", disk.path])
        self.r.run(sgdisk_args(lay))
        self._settle()
        for spec in lay.specs:
            self.r.run(["wipefs", "-a", part_path(disk.path, spec.number)], check=False)

    # ---- 2) formatar -----------------------------------------------------------------------
    def step_format(self) -> None:
        lay, plan = self.plan.layout, self.plan
        if lay.esp_new:
            self.r.run(["mkfs.fat", "-F", "32", "-n", "EFI", lay.esp])
        try:   # /boot e lido pelo GRUB: sem o recurso novo block-group-tree (btrfs-progs >= 6.19 liga por padrao)
            self.r.run(["mkfs.btrfs", "-f", "-L", "agbara-boot", "-O", "^block-group-tree", lay.boot])
        except InstallError:
            self.r.log("mkfs.btrfs sem '-O ^block-group-tree' falhou; repetindo com os padrões")
            self.r.run(["mkfs.btrfs", "-f", "-L", "agbara-boot", lay.boot])
        self.root_fs_dev = lay.root
        if plan.encrypt:
            self.r.run(["cryptsetup", "luksFormat", "--type", "luks2", "--batch-mode",
                        "--key-file=-", lay.root], input=plan.passphrase)
            self.r.run(["cryptsetup", "open", "--type", "luks", "--key-file=-", lay.root,
                        MAPPER_NAME], input=plan.passphrase)
            self.luks_open = True
            self.root_fs_dev = "/dev/mapper/" + MAPPER_NAME
        self.r.run(["mkfs.btrfs", "-f", "-L", "agbara", self.root_fs_dev])

    # ---- 3) montar -------------------------------------------------------------------------
    def _umount_automounts(self, dev: str) -> None:
        """Desmonta montagens automaticas (udisks/gvfs) de um volume que acabamos de criar."""
        if self.dry:
            self.r.log("(dry-run) desmontando montagens automáticas de %s" % dev)
            return
        out = self.r.run(["findmnt", "-rn", "-o", "TARGET", "-S", dev], check=False, quiet=True)
        for mp in reversed(out.split("\n")):
            mp = mp.strip()
            if mp and not mp.startswith(TARGET) and mp != TOP_MNT:
                self.r.run(["umount", mp], check=False)

    def mount_opts(self) -> str:
        opts = BASE_MOUNT_OPTS
        if not self.plan.disk.rotational:
            opts += ",discard=async"
        return opts

    def step_mount(self) -> None:
        plan, lay = self.plan, self.plan.layout
        opts = self.mount_opts()
        for dev in (self.root_fs_dev, lay.boot, lay.esp):
            if dev:
                self._umount_automounts(dev)
        self.mkdir(TOP_MNT)
        self.r.run(["mount", "-o", "noatime", self.root_fs_dev, TOP_MNT])
        self.mounted_top = True
        subvols = list(SUBVOLUMES) + ([("@swap", "/swap")] if plan.swap_gib else [])
        for name, _ in subvols:
            self.r.run(["btrfs", "subvolume", "create", "%s/%s" % (TOP_MNT, name)])
        self.r.run(["umount", TOP_MNT])
        self.mounted_top = False
        self.mkdir(TARGET)
        self.r.run(["mount", "-o", "%s,subvol=@" % opts, self.root_fs_dev, TARGET])
        self.mounted_target = True
        for name, mp in subvols[1:]:
            self.mkdir(self.path(mp))
            o = "noatime,subvol=@swap" if name == "@swap" else "%s,subvol=%s" % (opts, name)
            self.r.run(["mount", "-o", o, self.root_fs_dev, self.path(mp)])
        self.mkdir(self.path("/boot"))
        self.r.run(["mount", "-o", "noatime", lay.boot, self.path("/boot")])
        if plan.swap_gib:
            self._make_swapfile()

    def _make_swapfile(self) -> None:
        f = self.path("/swap/swapfile")
        size = "%dg" % self.plan.swap_gib
        p = self.r.run(["btrfs", "filesystem", "mkswapfile", "--size", size, f], check=False)
        if not self.dry and not os.path.exists(f):
            self.r.log("mkswapfile indisponível; usando o método manual")
            self.r.run(["truncate", "-s", "0", f])
            self.r.run(["chattr", "+C", f])
            self.r.run(["fallocate", "-l", size.replace("g", "G"), f])
            self.r.run(["chmod", "600", f])
            self.r.run(["mkswap", f])

    # ---- 4) copiar -------------------------------------------------------------------------
    def step_copy(self) -> None:
        if self.dry:
            for i in range(0, 101, 10):
                self._sub(i / 100.0, "Copiando os arquivos do sistema… %d%%" % i)
                time.sleep(0.2)
            self.r.log("(dry-run) rsync omitido")
            return
        src, mounted = find_squashfs_root(self.r)
        self.squash_mounted = mounted
        self.r.log("origem: " + src)

        def on_chunk(text: str) -> None:
            m = re.search(r"(\d{1,3})%", text)
            if m:
                pct = int(m.group(1))
                self._sub(pct / 100.0, "Copiando os arquivos do sistema… %d%%" % pct)

        common = ["--numeric-ids", "--no-inc-recursive", "--info=progress2",
                  src.rstrip("/") + "/", TARGET + "/"]
        rc, errs = self.r.stream(["rsync", "-aHAXS"] + common, on_chunk)
        if rc == 23 and rsync_errors_are_hardlink_only(errs):
            # hardlinks entre subvolumes sao impossiveis no btrfs: copia esses arquivos sem -H
            self.r.log("hardlinks entre subvolumes não são possíveis no btrfs; copiando esses arquivos sem -H")
            rc, errs = self.r.stream(["rsync", "-aAXS"] + common, on_chunk)
        if rc not in (0, 24):
            real = rsync_error_lines(errs)
            detail = "\n".join(real[:12]) + ("\n… e mais %d erros (veja o log)" % (len(real) - 12)
                                              if len(real) > 12 else "")
            raise InstallError("A cópia dos arquivos terminou com erros (rsync, código %d):\n%s" %
                               (rc, detail or "\n".join(errs[-6:])))
        if not glob.glob(self.path("/boot/vmlinuz-*")):
            raise InstallError("O kernel não foi encontrado em /boot após a cópia. A imagem do "
                               "sistema parece incompleta.")

    # ---- 5) configurar ------------------------------------------------------------------------
    def _bind_mounts(self) -> None:
        for d in ("dev", "proc", "sys", "run"):
            self.mkdir(self.path("/" + d))
            self.r.run(["mount", "--rbind", "/" + d, self.path("/" + d)])
            self.r.run(["mount", "--make-rslave", self.path("/" + d)])
            self.bound.append(self.path("/" + d))

    def step_configure(self) -> None:
        plan, lay = self.plan, self.plan.layout
        # ESP so depois da copia (FAT nao aceita chown/xattr do rsync)
        if plan.uefi:
            self.mkdir(self.path("/boot/efi"))
            self.r.run(["mount", lay.esp, self.path("/boot/efi")])
        self._bind_mounts()
        self._sub(0.1, "Gravando fstab e crypttab…")

        root_uuid = self.uuid_of(self.root_fs_dev)
        boot_uuid = self.uuid_of(lay.boot)
        esp_uuid = self.uuid_of(lay.esp) if plan.uefi else None
        self.write("/etc/fstab", fstab_text(root_uuid, boot_uuid, esp_uuid, self.mount_opts(),
                                            bool(plan.swap_gib)))
        if plan.encrypt:
            self.write("/etc/crypttab", crypttab_text(self.uuid_of(lay.root)), 0o600)
            self.ensure_line("/etc/cryptsetup-initramfs/conf-hook", "CRYPTSETUP=y")

        self._sub(0.3, "Configurando idioma, fuso e teclado…")
        self.write("/etc/hostname", plan.hostname + "\n")
        self.write("/etc/hosts", hosts_text(plan.hostname))
        self._configure_locale()
        self.write("/etc/timezone", plan.timezone + "\n")
        self.r.chroot(["ln", "-sf", "/usr/share/zoneinfo/" + plan.timezone, "/etc/localtime"])
        self.write("/etc/default/keyboard", keyboard_default_text(plan.kb_layout, plan.kb_variant))
        self.write("/etc/X11/xorg.conf.d/00-keyboard.conf",
                   xorg_keyboard_text(plan.kb_layout, plan.kb_variant))
        self.r.chroot(["setupcon", "--save"], check=False)
        if plan.rtc_local:
            self.write("/etc/adjtime", "0.0 0 0.0\n0\nLOCAL\n")

        self._sub(0.6, "Criando o usuário…")
        self._configure_users()

        self._sub(0.85, "Ajustes finais…")
        self.r.run(["rm", "-f", self.path("/etc/machine-id"), self.path("/var/lib/dbus/machine-id")])
        self.r.chroot(["systemd-machine-id-setup"], check=False)
        self.r.chroot(["ln", "-sf", "/etc/machine-id", "/var/lib/dbus/machine-id"], check=False)
        # o instalador nao fica no sistema instalado
        for p in ("/usr/lib/agbara-installer", "/usr/share/agbara-installer",
                  "/usr/local/bin/agbara-installer", "/usr/share/applications/agbara-installer.desktop"):
            self.r.run(["rm", "-rf", self.path(p)])

    def _configure_locale(self) -> None:
        loc = self.plan.locale
        gen = self.path("/etc/locale.gen")
        wanted = {"en_US.UTF-8", loc}
        self.r.log("habilitando locales: %s" % ", ".join(sorted(wanted)))
        if not self.dry:
            lines = []
            try:
                with open(gen, encoding="utf-8") as f:
                    lines = f.read().splitlines()
            except OSError:
                pass
            done = set()
            out = []
            for line in lines:
                bare = line.lstrip("# ").strip()
                key = bare.split()[0] if bare.split() else ""
                if key in wanted and bare.endswith("UTF-8"):
                    out.append(bare)
                    done.add(key)
                else:
                    out.append(line)
            for w in sorted(wanted - done):
                out.append("%s UTF-8" % w)
            with open(gen, "w", encoding="utf-8") as f:
                f.write("\n".join(out) + "\n")
        self.r.chroot(["locale-gen"])
        self.write("/etc/default/locale", "LANG=%s\n" % loc)

    def _configure_users(self) -> None:
        plan = self.plan
        groups = ["sudo"]
        if not self.dry:
            try:
                with open(self.path("/etc/group")) as f:
                    existing = {l.split(":")[0] for l in f}
            except OSError:
                existing = set()
            groups = [g for g in USER_GROUPS if g in existing]
        self.r.chroot(["useradd", "-m", "-s", "/bin/bash", "-c", plan.fullname, "-G",
                       ",".join(groups), plan.username])
        self.r.chroot(["chpasswd"], input="%s:%s\n" % (plan.username, plan.password))
        self.r.chroot(["passwd", "-l", "root"])
        self._set_avatar()

    def _set_avatar(self) -> None:
        """Foto na tela de login (AccountsService, pois o greeter nao le a pasta pessoal) e em ~/.face."""
        user = self.plan.username
        if self.dry:
            self.r.log("foto de perfil: %s" % (self.plan.avatar or "iniciais"))
            return
        try:
            data = avatar.png(self.plan.avatar, user)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            self.r.log("Aviso: não foi possível criar a foto de perfil: %s" % e)
            return
        for target in ("/var/lib/AccountsService/icons/" + user, "/home/%s/.face" % user):
            path = self.path(target)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
            os.chmod(path, 0o644)
        os.makedirs(self.path("/var/lib/AccountsService/users"), exist_ok=True)
        self.write("/var/lib/AccountsService/users/" + user, accountsservice_text(user))
        self.r.chroot(["chown", "%s:%s" % (user, user), "/home/%s/.face" % user])

    # ---- 6) remover live ------------------------------------------------------------------------
    def step_purge_live(self) -> None:
        installed = []
        if not self.dry:
            out = self.r.chroot(["dpkg-query", "-W", "-f=${db:Status-Abbrev} ${Package}\\n"] +
                                LIVE_PACKAGES, check=False)
            installed = [l.split()[1] for l in out.splitlines()
                         if l.startswith("ii ") and len(l.split()) == 2]
        else:
            installed = ["live-boot", "live-config"]
        if installed:
            self.r.chroot(["apt-get", "-y", "purge"] + installed)
        self.r.run(["rm", "-rf", self.path("/etc/live")])

    # ---- 7) initramfs -----------------------------------------------------------------------------
    def step_initramfs(self) -> None:
        kernels = ["dry-run"] if self.dry else sorted(
            os.path.basename(p)[len("vmlinuz-"):] for p in glob.glob(self.path("/boot/vmlinuz-*")))
        if not kernels:
            raise InstallError("Nenhum kernel encontrado em /boot.")
        for i, ver in enumerate(kernels):
            self._sub(i / len(kernels), "Gerando o initramfs (%s)…" % ver)
            exists = (not self.dry) and os.path.exists(self.path("/boot/initrd.img-" + ver))
            self.r.chroot(["update-initramfs", "-u" if exists else "-c", "-k", ver])

    # ---- 8) bootloader ------------------------------------------------------------------------------
    def step_bootloader(self) -> None:
        plan = self.plan
        if plan.uefi:
            # verificado ANTES de qualquer grub-install: um carregador que ja estava numa ESP
            # reaproveitada pertence a outro sistema e nao pode ser sobrescrito
            foreign_fallback = (not plan.layout.esp_new
                                and os.path.exists(self.path("/boot/efi/EFI/BOOT/BOOTX64.EFI")))
            try:
                self.r.chroot(["grub-install", "--target=x86_64-efi", "--efi-directory=/boot/efi",
                               "--bootloader-id=Agbara", "--recheck"])
            except InstallError:
                if foreign_fallback:
                    raise InstallError("Não foi possível registrar o Agbara no firmware UEFI. O plano B "
                                       "sobrescreveria o carregador EFI/BOOT/BOOTX64.EFI que já existia "
                                       "na partição EFI, por isso não foi usado.")
                self.r.log("grub-install com NVRAM falhou; tentando o caminho removível (EFI/BOOT)")
                self.r.chroot(["grub-install", "--target=x86_64-efi", "--efi-directory=/boot/efi",
                               "--removable", "--recheck"])
        else:
            self.r.chroot(["grub-install", "--target=i386-pc", "--recheck", plan.disk.path])
        self.r.chroot(["update-grub"])

    # ---- 9) finalizar ---------------------------------------------------------------------------------
    def step_finish(self) -> None:
        self.r.run(["sync"], check=False)
        if not self.dry:
            try:
                with open(self.path("/var/log/agbara-installer.log"), "w", encoding="utf-8") as out, \
                        open(LOG_PATH, encoding="utf-8") as src:
                    out.write(src.read())
            except OSError:
                pass

    # ---- limpeza (sempre) --------------------------------------------------------------------------------
    def _cleanup(self) -> None:
        for mp in reversed(self.bound):
            self.r.run(["umount", "-R", "-l", mp], check=False, quiet=True)
        self.bound = []
        if self.mounted_target or os.path.ismount(TARGET):
            self.r.run(["umount", "-R", TARGET], check=False)
            if os.path.ismount(TARGET):
                self.r.run(["umount", "-R", "-l", TARGET], check=False)
            self.mounted_target = False
        if self.mounted_top:
            self.r.run(["umount", TOP_MNT], check=False)
            self.mounted_top = False
        if self.squash_mounted:
            self.r.run(["umount", SQUASH_MNT], check=False)
            self.squash_mounted = False
        if self.luks_open:
            self._umount_automounts("/dev/mapper/" + MAPPER_NAME)
            self.r.run(["cryptsetup", "close", MAPPER_NAME], check=False)
            self.luks_open = False
