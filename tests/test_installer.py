# -*- coding: utf-8 -*-
"""Testes do instalador (sem GTK real e sem tocar em discos).

Rodar:  python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "config/includes.chroot/usr/lib/agbara-installer"))
import backend as b  # noqa: E402

LSBLK = {"blockdevices": [
    {"name": "/dev/sda", "path": "/dev/sda", "size": 512110190592, "model": "Samsung SSD", "vendor": "ATA ",
     "type": "disk", "rm": False, "ro": False, "rota": False, "tran": "sata", "pttype": "gpt",
     "children": [
         {"path": "/dev/sda1", "size": 536870912, "type": "part", "fstype": "vfat", "label": "EFI",
          "parttype": "C12A7328-F81F-11D2-BA4B-00A0C93EC93B", "mountpoints": [None]},
         {"path": "/dev/sda2", "size": 100 * b.GIB, "type": "part", "fstype": "ntfs", "label": "Windows",
          "parttype": "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7",
          "children": [{"path": "/dev/mapper/x", "type": "crypt", "mountpoints": ["/mnt/x"]}]}]},
    {"name": "/dev/loop0", "path": "/dev/loop0", "size": 1, "type": "disk"},
    {"name": "/dev/sr0", "path": "/dev/sr0", "size": 1, "type": "rom"},
    {"name": "/dev/nvme0n1", "path": "/dev/nvme0n1", "size": 256 * b.GIB, "type": "disk", "rm": "0",
     "ro": "0", "rota": "0", "pttype": None, "model": "NVMe"},
]}

PARTED = """BYT;
/dev/sda:1000215216s:scsi:512:512:gpt:ATA Samsung:;
1:34s:2047s:2014s:free;
1:2048s:1050623s:1048576s:fat32:EFI system partition:boot, esp;
2:1050624s:210000000s:208949377s:ntfs:Basic data partition:msftdata;
1:210000001s:1000215182s:790215182s:free;
"""


class Validacao(unittest.TestCase):
    def test_usuario(self):
        self.assertIsNone(b.validate_username("joao"))
        for bad in ("Joao", "1abc", "", "a b", "root", "x" * 40, "nobody"):
            self.assertIsNotNone(b.validate_username(bad), bad)

    def test_host_nome_senha(self):
        self.assertIsNone(b.validate_hostname("agbara-pc"))
        for bad in ("-a", "a_b", "", "a" * 64):
            self.assertIsNotNone(b.validate_hostname(bad), bad)
        self.assertIsNotNone(b.validate_fullname("a:b"))
        self.assertIsNone(b.validate_fullname("João Silva"))
        self.assertIsNotNone(b.validate_password("a", "b"))
        self.assertIsNone(b.validate_password("a", "a"))
        self.assertIsNotNone(b.validate_passphrase("curta", "curta"))
        self.assertIsNone(b.validate_passphrase("longa-o-bastante", "longa-o-bastante"))

    def test_sugestao(self):
        self.assertEqual(b.suggest_username("João Álvares"), "joao")
        self.assertEqual(b.suggest_username("9lives"), "u9lives")


class Discos(unittest.TestCase):
    def test_lsblk(self):
        disks = b.parse_lsblk(LSBLK)
        self.assertEqual([d.path for d in disks], ["/dev/sda", "/dev/nvme0n1"])
        sda = disks[0]
        self.assertFalse(sda.rotational)
        self.assertEqual(sda.model, "ATA Samsung SSD")
        self.assertEqual(sda.parts[0].parttype, b.PARTTYPE_ESP)
        self.assertEqual(sda.parts[1].mountpoints, ["/mnt/x"])
        self.assertEqual(disks[1].pttype, "")

    def test_nomes_de_particao(self):
        self.assertEqual(b.part_path("/dev/sda", 3), "/dev/sda3")
        self.assertEqual(b.part_path("/dev/nvme0n1", 3), "/dev/nvme0n1p3")
        self.assertEqual(b.part_path("/dev/mmcblk0", 1), "/dev/mmcblk0p1")

    def test_parted(self):
        g = b.parse_parted(PARTED)
        self.assertEqual((g.table, g.sector_size), ("gpt", 512))
        self.assertEqual(g.free, [(34, 2047), (210000001, 1000215182)])
        self.assertEqual(g.used_numbers, [1, 2])


class Layout(unittest.TestCase):
    def test_apagar_disco(self):
        lay = b.make_erase_layout("/dev/nvme0n1", True, True)
        self.assertEqual((lay.esp, lay.boot, lay.root), ("/dev/nvme0n1p2", "/dev/nvme0n1p3", "/dev/nvme0n1p4"))
        args = b.sgdisk_args(lay)
        self.assertEqual(args[0], "sgdisk")
        self.assertEqual(args[-1], "/dev/nvme0n1")
        self.assertIn("4:0:0", args)
        self.assertIn("4:8309", args)           # LUKS
        plain = b.sgdisk_args(b.make_erase_layout("/dev/sda", False, False))
        self.assertIn("4:8300", plain)

    def test_espaco_livre_reusa_esp_e_numera(self):
        disk = b.parse_lsblk(LSBLK)[0]
        geo = b.parse_parted(PARTED)
        lay = b.make_free_layout(disk, geo, uefi=True, encrypt=False)
        self.assertFalse(lay.esp_new)
        self.assertEqual(lay.esp, "/dev/sda1")
        self.assertEqual([s.number for s in lay.specs], [3, 4])      # 1 e 2 ja usadas
        boot, root = lay.specs
        self.assertEqual(int(boot.start) % 2048, 0)                  # alinhado a 1 MiB
        self.assertEqual(int(root.start), int(boot.end) + 1)
        self.assertEqual(int(root.end), (1000215182 + 1) // 2048 * 2048 - 1)   # usa o resto, alinhado
        self.assertLessEqual(int(root.end), 1000215182)
        self.assertGreaterEqual(int(boot.start), 210000001)          # dentro da regiao livre escolhida
        self.assertEqual(lay.root, "/dev/sda4")

    def test_espaco_livre_erros(self):
        disk = b.parse_lsblk(LSBLK)[0]
        geo = b.parse_parted(PARTED)
        geo.table = "msdos"
        with self.assertRaises(b.LayoutError):
            b.make_free_layout(disk, geo, True, False)
        small = b.parse_parted(PARTED)
        small.free = [(2048, 2048 + 10 * 2048 * 1024)]               # ~10 GiB
        with self.assertRaises(b.LayoutError):
            b.make_free_layout(disk, small, True, False)

    def test_bios_cria_bios_grub_uefi_cria_esp(self):
        disk = b.parse_lsblk(LSBLK)[0]
        disk.parts = []                                              # disco sem ESP
        geo = b.Geometry("gpt", 512, [(2048, 100 * b.GIB // 512)], [])
        uefi = b.make_free_layout(disk, geo, True, False)
        self.assertTrue(uefi.esp_new)
        self.assertEqual([s.name for s in uefi.specs], ["EFI", "agbara-boot", "agbara-root"])
        bios = b.make_free_layout(disk, geo, False, True)
        self.assertEqual([s.name for s in bios.specs], ["bios_grub", "agbara-boot", "agbara-crypt"])


class Configs(unittest.TestCase):
    def test_fstab(self):
        t = b.fstab_text("RR", "BB", "EE", "noatime,compress=zstd:3", True)
        for must in ("UUID=RR / btrfs subvol=@,noatime", "subvol=@home", "subvol=@log", "subvol=@cache",
                     "UUID=RR /swap btrfs subvol=@swap,noatime", "/swap/swapfile none swap",
                     "UUID=BB /boot btrfs", "UUID=EE /boot/efi vfat umask=0077"):
            self.assertIn(must, t)
        self.assertNotIn("/boot/efi", b.fstab_text("RR", "BB", None, "noatime", False))
        self.assertNotIn("swap", b.fstab_text("RR", "BB", None, "noatime", False))
        self.assertNotIn("ext4", t)

    def test_demais(self):
        self.assertIn("cryptroot UUID=LL none luks,discard", b.crypttab_text("LL"))
        self.assertIn('XKBLAYOUT="br"', b.keyboard_default_text("br", "abnt2"))
        self.assertIn('"XkbVariant" "abnt2"', b.xorg_keyboard_text("br", "abnt2"))
        self.assertNotIn("XkbVariant", b.xorg_keyboard_text("br", ""))
        self.assertIn("127.0.1.1\tpc", b.hosts_text("pc"))
        self.assertIn("Icon=/var/lib/AccountsService/icons/ana", b.accountsservice_text("ana"))

    def test_xkb(self):
        txt = "! layout\n  br      Portuguese (Brazil)\n  us      English (US)\n! variant\n  abnt2   br: Portuguese (Brazil, ABNT2)\n  intl    us: English (US, intl.)\n! option\n  grp   Switching\n"
        lay, var = b.parse_xkb_lst(txt)
        self.assertEqual(lay["br"], "Portuguese (Brazil)")
        self.assertEqual(var["br"], [("abnt2", "Portuguese (Brazil, ABNT2)")])


def make_plan(encrypt=False, swap=4, mode="erase", uefi=True):
    disk = b.parse_lsblk(LSBLK)[1]
    lay = b.make_erase_layout(disk.path, uefi, encrypt)
    return b.Plan(disk=disk, mode=mode, uefi=uefi, encrypt=encrypt, layout=lay, locale="pt_BR.UTF-8",
                  timezone="America/Sao_Paulo", kb_layout="br", kb_variant="abnt2", hostname="agbara-pc",
                  username="ana", fullname="Ana Souza", swap_gib=swap,
                  passphrase="SEGREDO-DE-DISCO-123", password="SENHA-DO-USUARIO-456")


def trace(plan):
    cmds = []
    r = b.Runner(log_path=None, dry_run=True, on_log=cmds.append)
    prog = []
    b.Installer(plan, r, progress=lambda f, t: prog.append((f, t))).run()
    return [c.split("] ", 1)[1] for c in cmds], prog


class Rsync(unittest.TestCase):
    SUMMARY = "rsync error: some files/attrs were not transferred (see previous errors) (code 23) at main.c(1316)"

    def test_so_hardlink_entre_subvolumes(self):
        errs = ['rsync: [receiver] link "/target/var/cache/x" => "usr/lib/x" failed: Invalid cross-device link (18)',
                self.SUMMARY]
        self.assertTrue(b.rsync_errors_are_hardlink_only(errs))
        self.assertEqual(len(b.rsync_error_lines(errs)), 1)

    def test_outros_erros_nao_sao_mascarados(self):
        mix = ['rsync: [receiver] link "/a" => "/b" failed: Invalid cross-device link (18)',
               'rsync: [receiver] lsetxattr "/target/x" failed: Operation not supported (95)', self.SUMMARY]
        self.assertFalse(b.rsync_errors_are_hardlink_only(mix))
        self.assertFalse(b.rsync_errors_are_hardlink_only([self.SUMMARY]))
        self.assertFalse(b.rsync_errors_are_hardlink_only([]))

    def test_stream_separa_erros_do_progresso(self):
        r = b.Runner(log_path=None)
        seen = []
        rc, errs = r.stream(["sh", "-c", "printf '  10  5%%  1MB/s\\r  20  9%%  1MB/s\\r'; echo 'rsync: falhou X' >&2; exit 23"],
                            seen.append)
        self.assertEqual(rc, 23)
        self.assertEqual(errs, ["rsync: falhou X"])
        self.assertTrue(all("falhou" not in x for x in seen))
        self.assertEqual(len(seen), 2)

    def test_boot_sem_block_group_tree_com_fallback(self):
        cmds, _ = trace(make_plan())
        self.assertTrue(any("mkfs.btrfs -f -L agbara-boot -O '^block-group-tree'" in c for c in cmds))


class AtalhoDesktop(unittest.TestCase):
    """agbara-live-desktop-icon com um 'gio' falso que simula a metadata do gvfs."""

    SCRIPT = os.path.join(ROOT, "config/includes.chroot/usr/local/bin/agbara-live-desktop-icon")
    DESKTOP = os.path.join(ROOT, "config/includes.chroot/usr/share/applications/agbara-installer.desktop")
    FAKE_GIO = r"""#!/bin/sh
# gio falso: metadata em arquivos em $STORE; registra as operacoes em $STORE/ops
S="$STORE"; mkdir -p "$S"
key() { printf '%s' "$1" | tr '/' '_'; }
case "$1" in
  set)  # gio set -t string FILE ATTR VALUE
        f="$4"; v="$6"
        n=$(cat "$S/fails" 2>/dev/null || echo 0)
        if [ "$n" -gt 0 ]; then echo $((n-1)) > "$S/fails"; echo "gio: falha simulada" >&2; exit 1; fi
        echo "set $f" >> "$S/ops"; printf '%s' "$v" > "$S/$(key "$(realpath "$f")")" ;;
  info) f="$4"; k="$S/$(key "$(realpath "$f" 2>/dev/null)")"
        [ -f "$k" ] && echo "  metadata::xfce-exe-checksum: $(cat "$k")" ;;
  move) echo "move $2 $3" >> "$S/ops"
        k="$S/$(key "$(realpath "$2")")"; mv "$2" "$3"
        [ -f "$k" ] && mv "$k" "$S/$(key "$(realpath "$3")")" ;;
esac
"""

    def run_script(self, fails=0, live=True):
        import hashlib
        import subprocess
        import tempfile
        tmp = tempfile.mkdtemp()
        bindir, home, store = (os.path.join(tmp, d) for d in ("bin", "home", "store"))
        for d in (bindir, home, os.path.join(home, ".config"), store):
            os.makedirs(d)
        with open(os.path.join(bindir, "gio"), "w") as f:
            f.write(self.FAKE_GIO)
        os.chmod(os.path.join(bindir, "gio"), 0o755)
        with open(os.path.join(bindir, "xdg-user-dir"), "w") as f:      # o container de teste nao o tem
            f.write('#!/bin/sh\necho "$HOME/Área de Trabalho"\n')
        os.chmod(os.path.join(bindir, "xdg-user-dir"), 0o755)
        with open(os.path.join(store, "fails"), "w") as f:
            f.write(str(fails))
        with open(os.path.join(home, ".config", "user-dirs.dirs"), "w") as f:
            f.write('XDG_DESKTOP_DIR="$HOME/Área de Trabalho"\n')
        cmdline = os.path.join(tmp, "cmdline")
        with open(cmdline, "w") as f:
            f.write("BOOT_IMAGE=/live/vmlinuz boot=live components quiet\n" if live else "quiet\n")
        env = dict(os.environ, HOME=home, XDG_CONFIG_HOME=os.path.join(home, ".config"), STORE=store,
                   PATH=bindir + ":" + os.environ["PATH"], AGBARA_CMDLINE=cmdline, AGBARA_DESKTOP_SRC=self.DESKTOP)
        p = subprocess.run(["sh", self.SCRIPT], env=env, capture_output=True, text=True, timeout=60)
        with open(self.DESKTOP, "rb") as f:
            want = hashlib.sha256(f.read()).hexdigest()
        return p, home, store, want

    def test_launcher_confiavel_e_ordem_das_operacoes(self):
        p, home, store, want = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        desk = os.path.join(home, "Área de Trabalho")
        dest = os.path.join(desk, "agbara-installer.desktop")
        self.assertTrue(os.path.isfile(dest))
        self.assertTrue(os.access(dest, os.X_OK))                          # bit de execucao
        with open(os.path.join(store, os.path.realpath(dest).replace("/", "_"))) as f:
            self.assertEqual(f.read(), want)                               # checksum = sha256 do conteudo
        with open(os.path.join(store, "ops")) as fh:
            ops = fh.read().splitlines()
        self.assertTrue(ops[0].startswith("set ") and ".agbara-installer.desktop.new" in ops[0])
        self.assertTrue(ops[1].startswith("move "))                        # metadata ANTES de o arquivo aparecer
        self.assertFalse(os.path.exists(os.path.join(desk, ".agbara-installer.desktop.new")))

    def test_tenta_de_novo_quando_o_gvfs_demora(self):
        p, home, store, want = self.run_script(fails=2)
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(os.path.join(store, "ops")) as fh:
            ops = fh.read().splitlines()
        self.assertTrue(ops[0].startswith("set ") and ops[1].startswith("move "))

    def test_fora_do_live_nao_faz_nada(self):
        p, home, store, _ = self.run_script(live=False)
        self.assertEqual(p.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(home, "Área de Trabalho")))

    def test_arquivo_desktop_tem_campos_basicos(self):
        txt = open(self.DESKTOP, encoding="utf-8").read()
        for need in ("Type=Application", "Version=1.0", "Exec=/usr/local/bin/agbara-installer",
                     "Terminal=false", "Name=Instalar Agbara Linux"):
            self.assertIn(need, txt)
        self.assertTrue(os.access(self.DESKTOP, os.X_OK))


class Instalacao(unittest.TestCase):
    def idx(self, cmds, needle):
        for i, c in enumerate(cmds):
            if needle in c:
                return i
        self.fail("comando ausente: %s" % needle)

    def test_ordem_com_criptografia(self):
        cmds, prog = trace(make_plan(encrypt=True))
        order = ["sgdisk --zap-all", "mkfs.fat", "cryptsetup luksFormat", "cryptsetup open", "mkfs.btrfs -f -L agbara ",
                 "btrfs subvolume create /run/agbara-btrfs-top/@swap", "rsync", "locale-gen", "useradd", "chpasswd",
                 "apt-get -y purge", "update-initramfs", "grub-install --target=x86_64-efi", "cryptsetup close"]
        pos = [self.idx(cmds, o) for o in order]
        self.assertEqual(pos, sorted(pos), list(zip(order, pos)))
        self.assertIn("mkswapfile", " ".join(cmds))
        self.assertEqual(prog[-1][0], 1.0)
        fr = [p[0] for p in prog]
        self.assertEqual(fr, sorted(fr))

    def test_sem_criptografia_e_bios(self):
        cmds, _ = trace(make_plan(encrypt=False, swap=0, uefi=False))
        joined = "\n".join(cmds)
        self.assertNotIn("cryptsetup", joined)
        self.assertNotIn("@swap", joined)
        self.assertIn("grub-install --target=i386-pc --recheck /dev/nvme0n1", joined)
        self.assertNotIn("/boot/efi", joined.replace("rm -rf", ""))   # sem ESP montada em BIOS

    def test_so_btrfs(self):
        cmds, _ = trace(make_plan())
        mk = [c for c in cmds if c.startswith("$ mkfs.")]
        self.assertTrue(mk)
        for c in mk:
            self.assertTrue("mkfs.btrfs" in c or "mkfs.fat" in c, c)

    def test_segredos_nunca_no_log(self):
        cmds, _ = trace(make_plan(encrypt=True))
        blob = "\n".join(cmds)
        self.assertNotIn("SEGREDO-DE-DISCO-123", blob)
        self.assertNotIn("SENHA-DO-USUARIO-456", blob)
        self.assertIn("entrada via stdin omitida", blob)

    def test_limpeza_mesmo_com_erro(self):
        cmds = []
        r = b.Runner(log_path=None, dry_run=True, on_log=cmds.append)
        inst = b.Installer(make_plan(encrypt=True), r)
        inst.step_copy = lambda: (_ for _ in ()).throw(b.InstallError("boom"))
        with self.assertRaises(b.InstallError):
            inst.run()
        joined = "\n".join(cmds)
        self.assertIn("umount -R /target", joined)
        self.assertIn("cryptsetup close cryptroot", joined)
        self.assertLess(joined.index("desmontando montagens automáticas de /dev/mapper/cryptroot"),
                        joined.index("cryptsetup close cryptroot"))


class Fresh:
    """Cada chamada devolve um MagicMock NOVO (como widgets GTK distintos)."""

    def __init__(self, name):
        self._n = name

    def __call__(self, *a, **k):
        return mock.MagicMock(name=self._n)

    def __getattr__(self, attr):
        if attr.startswith("__"):
            raise AttributeError(attr)
        return Fresh(self._n + "." + attr)


class FakeNamespace:
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return Fresh(name)


def make_combo(*_a, **_k):
    """ComboBoxText minimo, com estado real (indice ativo e itens)."""
    c = mock.MagicMock()
    st = {"items": [], "active": -1}
    c.append_text.side_effect = lambda t: st["items"].append(t)
    c.remove_all.side_effect = lambda: (st["items"].clear(), st.update(active=-1))
    c.set_active.side_effect = lambda i: st.update(active=i)
    c.get_active.side_effect = lambda: st["active"]
    c.get_active_text.side_effect = lambda: (st["items"][st["active"]]
                                             if 0 <= st["active"] < len(st["items"]) else "")
    return c


def setv(method, value):
    method.side_effect = lambda *a, **k: value


class Worker(unittest.TestCase):
    def test_plano_ida_e_volta_json(self):
        plan = make_plan(encrypt=True)
        d = json.loads(json.dumps(b.plan_to_dict(plan)))
        back = b.plan_from_dict(d)
        self.assertEqual(back, plan)
        self.assertEqual((back.passphrase, back.password), (plan.passphrase, plan.password))
        self.assertIsInstance(back.disk.parts, list)
        self.assertIsInstance(back.layout.specs[0], b.PartSpec)

    def run_worker(self, plan, raw=None):
        import io
        out = io.StringIO()
        inp = io.StringIO(raw if raw is not None else json.dumps(b.plan_to_dict(plan)) + "\n")
        rc = b.worker_main(stdin=inp, stdout=out, dry_run=True)
        return rc, [json.loads(l) for l in out.getvalue().splitlines()]

    def test_protocolo_ok(self):
        rc, msgs = self.run_worker(make_plan(encrypt=True))
        self.assertEqual(rc, 0)
        self.assertEqual(msgs[-1], {"done": True})
        prog = [m["progress"][0] for m in msgs if "progress" in m]
        self.assertEqual(prog, sorted(prog))
        self.assertEqual(prog[-1], 1.0)
        blob = json.dumps(msgs)
        self.assertNotIn("SEGREDO-DE-DISCO-123", blob)       # o que vai para a UI nao tem segredos
        self.assertNotIn("SENHA-DO-USUARIO-456", blob)

    def test_protocolo_erro(self):
        rc, msgs = self.run_worker(None, raw="isto nao e json\n")
        self.assertEqual(rc, 1)
        self.assertIn("error", msgs[-1])

    def test_processo_real_pelo_ponto_de_entrada(self):
        """agbara-installer --worker --dry-run como processo de verdade, plano por stdin."""
        import subprocess
        script = os.path.join(ROOT, "config/includes.chroot/usr/lib/agbara-installer/agbara-installer")
        p = subprocess.run([sys.executable, script, "--worker", "--dry-run"],
                           input=json.dumps(b.plan_to_dict(make_plan(encrypt=True))) + "\n",
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        msgs = [json.loads(l) for l in p.stdout.splitlines()]
        self.assertEqual(msgs[-1], {"done": True})
        self.assertEqual(p.stderr, "")

    def test_ui_fechada_nao_derruba(self):
        class Broken:
            def write(self, *_):
                raise BrokenPipeError()

            def flush(self):
                raise BrokenPipeError()
        rc = b.worker_main(stdin=__import__("io").StringIO(json.dumps(b.plan_to_dict(make_plan())) + "\n"),
                           stdout=Broken(), dry_run=True)
        self.assertEqual(rc, 0)


class Interface(unittest.TestCase):
    """Fumaca da UI com um gi falso: pega erros de logica/nomes, nao valida a API do GTK."""

    @classmethod
    def setUpClass(cls):
        import types
        gtk = FakeNamespace()
        gtk.ComboBoxText = Fresh("ComboBoxText")
        gtk.ComboBoxText = mock.MagicMock(side_effect=make_combo)
        gtk.ComboBoxText.new_with_entry = make_combo
        glib = FakeNamespace()
        glib.Error = Exception
        glib.markup_escape_text = lambda t: t
        repo = types.ModuleType("gi.repository")
        repo.Gtk, repo.Gdk, repo.GdkPixbuf, repo.GLib = gtk, FakeNamespace(), FakeNamespace(), glib
        gi = types.ModuleType("gi")
        gi.require_version = lambda *a: None
        gi.repository = repo
        cls.patch = mock.patch.dict(sys.modules, {"gi": gi, "gi.repository": repo})
        cls.patch.start()
        sys.modules.pop("ui", None)
        import ui
        cls.ui = ui

    @classmethod
    def tearDownClass(cls):
        cls.patch.stop()
        sys.modules.pop("ui", None)

    def app(self):
        a = self.ui.InstallerApp(dry_run=True)
        setv(a.cb_locale.get_active_text, "pt_BR.UTF-8")
        setv(a.cb_tz.get_active_text, "America/Sao_Paulo")
        a.disk_view.get_selection.return_value.get_selected.return_value = (None, None)
        a.rb_swap_auto.get_active.return_value = False
        a.spin_swap.get_value_as_int.return_value = 0
        return a

    def test_constroi_e_valida_regiao(self):
        a = self.app()
        setv(a.cb_kb.get_active, a.kb_codes.index("br"))
        self.assertIsNone(a._validate_region())
        setv(a.cb_kb.get_active, -1)
        self.assertIsNotNone(a._validate_region())
        setv(a.cb_kb.get_active, a.kb_codes.index("br"))
        setv(a.cb_locale.get_active_text, "xx_XX")
        self.assertIsNotNone(a._validate_region())

    def test_validacao_usuario(self):
        a = self.app()
        vals = {"e_full": "Ana Souza", "e_user": "ana", "e_host": "pc", "e_pw1": "x", "e_pw2": "x"}
        for k, v in vals.items():
            getattr(a, k).get_text.return_value = v
        self.assertIsNone(a._validate_user())
        a.e_pw2.get_text.return_value = "y"
        self.assertIn("conferem", a._validate_user())

    def test_disco_e_plano(self):
        a = self.app()
        disk = b.parse_lsblk(LSBLK)[1]
        a.disks = [disk]
        a._selected_disk = lambda: disk
        a.rb_erase.get_active.return_value = True
        a.pass1.get_text.return_value = "curta"
        a.pass2.get_text.return_value = "curta"
        self.assertIn("8 caracteres", a._validate_disk())
        a.pass1.get_text.return_value = a.pass2.get_text.return_value = "senha-bem-longa"
        self.assertIsNone(a._validate_disk())
        self.assertTrue(a.layout.specs)
        disk.is_live = True
        self.assertIn("ISO", a._validate_disk())
        disk.is_live = False
        setv(a.cb_kb.get_active, a.kb_codes.index("br"))
        setv(a.cb_var.get_active, 0)
        for k, v in {"e_full": "Ana", "e_user": "ana", "e_host": "pc", "e_pw1": "s"}.items():
            getattr(a, k).get_text.return_value = v
        plan = a._build_plan()
        self.assertTrue(plan.encrypt)
        self.assertEqual((plan.username, plan.swap_gib, plan.passphrase), ("ana", 0, "senha-bem-longa"))
        self.assertNotIn("senha-bem-longa", repr(plan))

    def test_escolha_da_foto(self):
        a = self.app()
        a.avatar_names = ["", "02-lua"]
        dlg = mock.MagicMock()
        a._avatar_dialog = lambda: dlg
        a.e_user.get_text.return_value = "ana"
        for response, expected in ((1, "02-lua"), (-6, "02-lua"), (0, "")):
            dlg.run.return_value = response
            a._on_edit_avatar()
            self.assertEqual(a.avatar, expected)

    def test_mensagens_do_worker(self):
        a = self.app()
        a._on_message({"log": "linha"})
        a._on_message({"progress": [0.5, "Copiando"]})
        a.progress.set_fraction.assert_called_with(0.5)
        a.installing = True
        a._on_message({"done": True})
        self.assertTrue(a.worker_finished)
        self.assertFalse(a.installing)
        self.assertEqual(self.ui.PAGES[a.step][0], "finish")
        b2 = self.app()
        b2.installing = True
        b2._on_message({"error": "falhou"})
        self.assertEqual(self.ui.PAGES[b2.step][0], "disk")         # o plano precisa ser refeito

    def test_worker_da_ui_com_subprocesso_real(self):
        """A thread da UI inicia o worker real (dry-run) e repassa as mensagens."""
        a = self.app()
        a.plan = make_plan(encrypt=True)
        a.installing = True
        self.ui.GLib.idle_add = lambda f, *args: f(*args)
        a._worker()
        self.assertTrue(a.worker_finished)
        self.assertEqual(self.ui.PAGES[a.step][0], "finish")
        self.assertFalse(a.installing)

    def test_resumo_em_grade(self):
        a = self.app()
        a._build_plan = lambda: make_plan(encrypt=True)
        a._enter_summary()
        self.assertEqual(a.plan.username, "ana")
        self.assertIn("apagados", a.summary_warn.set_text.call_args[0][0])
        self.assertEqual(a.summary_grid.attach.call_count, 2 * len(b.describe_plan(a.plan)))
        a._build_plan = lambda: make_plan(mode="free")
        a._enter_summary()
        self.assertIn("preservadas", a.summary_warn.set_text.call_args[0][0])

    def test_navegacao(self):
        a = self.app()
        setv(a.cb_kb.get_active, a.kb_codes.index("br"))
        a._on_next()
        self.assertEqual(self.ui.PAGES[a.step][0], "region")
        a._on_back()
        self.assertEqual(a.step, 0)

    def test_apos_falha_descarta_plano_e_avisa(self):
        a = self.app()
        a.dry_run = False
        a._dialog = mock.MagicMock()
        a._refresh_disks = mock.MagicMock()
        a.plan, a.layout = make_plan(), make_plan().layout
        a._done("falhou")
        self.assertIsNone(a.plan)
        self.assertIsNone(a.layout)
        a._on_delete()
        self.assertIn("pode ter sido alterado", a._dialog.call_args[0][3])

    def test_atualizar_lista(self):
        a = self.app()
        nvme, sda = b.parse_lsblk(LSBLK)[1], b.parse_lsblk(LSBLK)[0]
        a.disks, a._disks_listed = [nvme], True
        a._selected_disk = lambda: nvme
        a.geo_cache["x"] = 1
        a.disk_view.reset_mock()
        with mock.patch.object(b, "list_disks", return_value=[sda, nvme]):
            a._refresh_disks()
        self.assertEqual(a.geo_cache, {})
        a.disk_view.set_cursor.assert_called_once()          # manteve o mesmo disco
        a.disk_view.reset_mock()
        with mock.patch.object(b, "list_disks", return_value=[sda]):
            a._refresh_disks()
        a.disk_view.set_cursor.assert_not_called()           # sumiu: nao escolhe outro
        a.disk_view.get_selection.return_value.unselect_all.assert_called_once()


class Correcoes(unittest.TestCase):
    def test_nome_de_grupo_do_sistema(self):
        groups = {"users": 100, "sudo": 27, "agbara": 1000}

        def fake(name):
            return mock.Mock(gr_gid=groups[name])
        with mock.patch.object(b.grp, "getgrnam", fake), \
                mock.patch.object(b.pwd, "getpwnam", side_effect=KeyError):
            for bad in ("users", "sudo", "nogroup"):
                self.assertIsNotNone(b.validate_username(bad), bad)
            self.assertIsNone(b.validate_username("agbara"))

    def test_swap_entra_no_espaco_minimo(self):
        self.assertEqual(b.min_erase_size(8), b.MIN_DISK + 8 * b.GIB)
        disk = b.Disk("/dev/sda", 30 * b.GIB)
        geo = b.Geometry("gpt", 512, [(2048, 30 * b.GIB // 512 - 34)], [])
        b.make_free_layout(disk, geo, True, False, 8)
        with self.assertRaises(b.LayoutError) as ctx:
            b.make_free_layout(disk, geo, True, False, 16)
        self.assertIn("swap", str(ctx.exception))

    def test_disco_reconferido(self):
        planned = b.parse_lsblk(LSBLK)[0]
        b.check_disk_unchanged(planned, b.parse_lsblk(LSBLK))
        for change in (lambda d: setattr(d, "size", 1), lambda d: setattr(d, "serial", "outro"),
                       lambda d: setattr(d, "is_live", True), lambda d: d.parts.pop()):
            disks = b.parse_lsblk(LSBLK)
            change(disks[0])
            with self.assertRaises(b.InstallError):
                b.check_disk_unchanged(planned, disks)
        with self.assertRaises(b.InstallError):
            b.check_disk_unchanged(planned, [])

    def bootloader(self, esp_new, fallback_exists):
        plan = make_plan()
        plan.layout.esp_new = esp_new
        inst = b.Installer(plan, b.Runner(log_path=None, dry_run=True))
        calls = []

        def chroot(argv, **_k):
            calls.append(argv)
            if argv[0] == "grub-install" and "--removable" not in argv:
                raise b.InstallError("sem NVRAM")
        inst.r.chroot = chroot
        with mock.patch.object(b.os.path, "exists", return_value=fallback_exists):
            inst.step_bootloader()
        return calls

    def test_fallback_nao_sobrescreve_outro_sistema(self):
        with self.assertRaises(b.InstallError):
            self.bootloader(esp_new=False, fallback_exists=True)
        for args in ((False, False), (True, True)):
            self.assertTrue(any("--removable" in c for c in self.bootloader(*args)))

class SegurancaDoBuild(unittest.TestCase):
    """Roda o hook do repositorio APT numa raiz temporaria, com apt-get substituido."""

    def run_hook(self, key_text=None):
        import shutil
        import subprocess
        import tempfile
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        keys = os.path.join(root, "usr/share/agbara/keys")
        os.makedirs(keys)
        src = os.path.join(ROOT, "config/includes.chroot/usr/share/agbara/keys/agbara-apt.asc")
        with open(os.path.join(keys, "agbara-apt.asc"), "w") as f:
            f.write(open(src).read() if key_text is None else key_text)
        with open(os.path.join(ROOT, "config/hooks/normal/0050-agbara-apt-repo.hook.chroot")) as f:
            hook = "".join(l for l in f if not l.startswith("export PATH="))
        stub = os.path.join(root, "bin/apt-get")
        os.makedirs(os.path.dirname(stub))
        with open(stub, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(stub, 0o755)
        env = dict(os.environ, AGBARA_ROOT=root,
                   PATH=os.path.dirname(stub) + os.pathsep + os.environ["PATH"])
        p = subprocess.run(["sh", "-c", hook], capture_output=True, text=True, env=env, timeout=60)
        return root, p

    def test_chave_fixada_e_pin(self):
        root, p = self.run_hook()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertGreater(os.path.getsize(os.path.join(root, "etc/apt/keyrings/agbara-apt.gpg")), 0)
        with open(os.path.join(root, "etc/apt/preferences.d/agbara-apt")) as f:
            self.assertIn("Pin-Priority: -1", f.read())

    def test_chave_errada_interrompe(self):
        root, p = self.run_hook("isto nao e uma chave\n")
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(root, "etc/apt/sources.list.d/agbara-apt.list")))

class Perfil(unittest.TestCase):
    DIR = os.path.join(ROOT, "config/includes.chroot/usr/share/agbara-installer/avatars")

    def test_iniciais(self):
        import avatar
        for user, text in (("ana.souza", "AS"), ("joao_da-silva", "JD"), ("mateus", "MA"), ("a", "A"), ("", "?")):
            self.assertEqual(avatar.initials(user), text, user)
        self.assertIn(b">AS</text>", avatar.svg("", "ana.souza"))

    def test_fotos_prontas(self):
        import xml.dom.minidom
        import avatar
        names = avatar.presets(self.DIR)
        self.assertEqual(len(names), 8)
        for n in names:
            xml.dom.minidom.parseString(avatar.svg(n, "x", self.DIR))
        with self.assertRaises(ValueError):
            avatar.svg("../../etc/passwd", "x", self.DIR)


if __name__ == "__main__":
    unittest.main()
