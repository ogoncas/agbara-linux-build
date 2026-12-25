# -*- coding: utf-8 -*-
"""Interface GTK3 do instalador do Agbara Linux."""

import glob
import json
import os
import subprocess
import sys
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk  # noqa: E402

import avatar  # noqa: E402
import backend  # noqa: E402

ART_DIR = "/usr/share/agbara-installer/art"
LOGO = os.path.join(ART_DIR, "logo.png")      # PNG: nao depende de carregador SVG
SCRIPT = os.path.join(os.path.dirname(os.path.realpath(__file__)), "agbara-installer")

CSS = b"""
/* Cantos retos em todo o instalador (inclusive botoes, campos, barras e dialogos). */
* { border-radius: 0; -gtk-outline-radius: 0; }

/* Paleta Arc-Dark: janela #383c4a, painel escuro #2f343f, campos #404552, borda #2b2e39,
   texto #d3dae3, texto secundario #7c818c, destaque #5294e2. */
#sidebar { background-color: #2f343f; border-right: 1px solid #2b2e39; }
#brand { color: #ffffff; font-size: 16px; font-weight: bold; }
#brand-sub { color: #7c818c; font-size: 11px; }
#sidebar label.step { color: #7c818c; padding: 11px 20px 11px 17px; border-left: 3px solid transparent; }
#sidebar label.step-done { color: #d3dae3; }
#sidebar label.step-current { color: #ffffff; font-weight: bold; background-color: #383c4a;
                              border-left: 3px solid #5294e2; }

.page-title { color: #ffffff; font-size: 19px; font-weight: bold; }
.section-title { color: #5294e2; font-size: 11px; font-weight: bold; }
.field-label { color: #d3dae3; }
.summary-key { color: #7c818c; }
.summary-val { color: #ffffff; }
.card { background-color: #404552; border: 1px solid #2b2e39; padding: 26px 30px; }
.hint { color: #7c818c; }
.error { color: #f04a50; }
.warn { color: #f08437; font-weight: bold; }

#navbar { background-color: #2f343f; border-top: 1px solid #2b2e39; }
/* Mesma caixa nos tres botoes. Ilusao de otica: um preenchimento claro/saturado ao lado de botoes
   escuros parece maior. Compensa-se com borda VISIVEL nos neutros (contorno definido) e borda mais
   ESCURA no botao de acao (a borda clara nao "incha" a area colorida). */
#navbar button { min-width: 100px; min-height: 22px; padding: 8px 20px; margin: 0; border-width: 1px;
                 border-style: solid; border-color: #5a6175; outline-offset: -4px; }
/* Contorno duplo no botao de acao: borda escura de 1px + 1px escuro por dentro (sombra interna,
   nao altera o tamanho). Fica bem aparente e "recorta" a area colorida. */
#navbar button.primary, #navbar button.danger { background-image: none; color: #ffffff;
                                                box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.22); }
#navbar button.primary { background-color: #4dadd4; border-color: #1d5f7d; }
#navbar button.primary:hover { background-color: #63bbe0; }
#navbar button.primary:active { background-color: #3d98bd; }
#navbar button.danger { background-color: #f04a50; border-color: #8f2227; }
#navbar button.danger:hover { background-color: #f3686d; }
#navbar button.danger:active { background-color: #d63b41; }
#avatar-edit { padding: 0; border: 2px solid transparent; background-image: none;
               background-color: transparent; box-shadow: none; }
#avatar-edit:hover, #avatar-edit:focus { border-color: #5294e2; }
#avatar-options button { padding: 4px; border: 2px solid transparent; background-image: none;
                         background-color: transparent; box-shadow: none; }
#avatar-options button:hover { border-color: #7c818c; }
#avatar-options button.selected { border-color: #5294e2; background-color: #5294e2; }
progressbar trough, progressbar progress { min-height: 10px; }
"""

PENCIL_SVG = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
              b'<rect width="24" height="24" fill="#2f343f"/>'
              b'<g fill="#ffffff"><path d="M5 16.2 L14.6 6.6 L17.4 9.4 L7.8 19 L5 19 Z"/>'
              b'<path d="M15.6 5.6 L17 4.2 L19.8 7 L18.4 8.4 Z"/></g></svg>')

PAGES = [("welcome", "Boas-vindas"), ("region", "Região e teclado"), ("disk", "Disco"),
         ("user", "Usuário"), ("summary", "Resumo"), ("install", "Instalação"),
         ("finish", "Concluído")]


def _label(text="", wrap=True, css=None, markup=False):
    lbl = Gtk.Label()
    if markup:
        lbl.set_markup(text)
    else:
        lbl.set_text(text)
    lbl.set_xalign(0)
    lbl.set_line_wrap(wrap)
    if css:
        lbl.get_style_context().add_class(css)
    return lbl


def _page_box(title_text):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    box.set_border_width(32)
    box.pack_start(_label(title_text, css="page-title"), False, False, 0)
    box.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)
    return box


def _section(text):
    lbl = _label(text.upper(), wrap=False, css="section-title")
    lbl.set_margin_top(8)
    return lbl


def _grid():
    g = Gtk.Grid()
    g.set_row_spacing(12)
    g.set_column_spacing(18)
    return g


def _row(grid, row, text, widget):
    grid.attach(_label(text, wrap=False, css="field-label"), 0, row, 1, 1)
    widget.set_hexpand(True)
    grid.attach(widget, 1, row, 1, 1)


class InstallerApp:
    def __init__(self, dry_run=False):
        self.dry_run = dry_run
        self.step = 0
        self.installing = False
        self.finished_ok = False
        self.disk_touched = False      # uma instalacao real falhou: o disco pode ter mudado
        self.disks = []
        self._disks_listed = False
        self.geo_cache = {}
        self.layout = None
        self.plan = None
        self.username_touched = False
        self.avatar = ""              # vazio = iniciais do nome de usuario
        self._suggesting = False
        self.slide_index = 0
        self.slides = sorted(glob.glob(os.path.join(ART_DIR, "slide*.png")))
        self.worker_finished = False

        self.locales = backend.list_locales()
        self.timezones = backend.list_timezones()
        self.kb_layouts, self.kb_variants = backend.load_keyboards()
        self.kb_codes = sorted(self.kb_layouts, key=lambda c: self.kb_layouts[c].lower())
        self.kb_variant_codes = [""]

        self._load_css()
        self.win = Gtk.Window(title="Instalar Agbara Linux" + (" [MODO DE TESTE]" if dry_run else ""))
        self.win.set_default_size(1000, 680)
        self.win.set_position(Gtk.WindowPosition.CENTER)
        self.win.set_icon_name("agbara-logo")
        self.win.connect("delete-event", self._on_delete)
        self.win.connect("destroy", lambda *_: Gtk.main_quit())
        self._build()

    # ------------------------------------------------------------------ construcao
    @staticmethod
    def _load_css():
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def _build(self):
        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.win.add(root)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        side.set_name("sidebar")
        side.set_size_request(230, -1)
        if os.path.exists(LOGO):
            try:
                pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(LOGO, 72, 72, True)
                logo = Gtk.Image.new_from_pixbuf(pix)
                logo.set_margin_top(30)
                logo.set_margin_bottom(12)
                side.pack_start(logo, False, False, 0)
            except GLib.Error:
                pass
        brand = _label("Agbara Linux", wrap=False)
        brand.set_name("brand")
        brand.set_xalign(0.5)
        side.pack_start(brand, False, False, 0)
        sub_brand = _label("Instalador", wrap=False)
        sub_brand.set_name("brand-sub")
        sub_brand.set_xalign(0.5)
        sub_brand.set_margin_bottom(26)
        side.pack_start(sub_brand, False, False, 0)
        self.step_labels = []
        for i, (_, name) in enumerate(PAGES):
            lbl = _label("%d   %s" % (i + 1, name), wrap=False, css="step")
            side.pack_start(lbl, False, False, 0)
            self.step_labels.append(lbl)
        root.pack_start(side, False, False, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.pack_start(right, True, True, 0)
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        builders = [self._page_welcome, self._page_region, self._page_disk, self._page_user,
                    self._page_summary, self._page_install, self._page_finish]
        for (key, _), build in zip(PAGES, builders):
            sw = Gtk.ScrolledWindow()          # telas baixas: a pagina rola em vez de esticar a janela
            sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            sw.add(build())
            self.stack.add_named(sw, key)
        right.pack_start(self.stack, True, True, 0)

        self.msg = _label("", css="error")
        self.msg.set_margin_start(32)
        self.msg.set_margin_end(32)
        self.msg.set_margin_bottom(8)
        right.pack_start(self.msg, False, False, 0)

        # border_width no GTK3 e margem POR FORA da caixa CSS: o fundo escuro fica na caixa externa
        # (faixa continua) e o respiro vai em margens da caixa interna.
        navbar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        navbar.set_name("navbar")
        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        nav.set_margin_start(32)
        nav.set_margin_end(32)
        nav.set_margin_top(14)
        nav.set_margin_bottom(14)
        self.btn_cancel = Gtk.Button(label="Cancelar")
        self.btn_cancel.connect("clicked", lambda *_: self.win.close())
        self.btn_back = Gtk.Button(label="Voltar")
        self.btn_back.connect("clicked", self._on_back)
        self.btn_next = Gtk.Button(label="Avançar")
        self.btn_next.get_style_context().add_class("primary")
        self.btn_next.connect("clicked", self._on_next)
        sizes = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.BOTH)           # mesma largura e altura nos tres
        for btn in (self.btn_cancel, self.btn_back, self.btn_next):
            btn.set_size_request(124, 38)
            sizes.add_widget(btn)
        nav.pack_start(self.btn_cancel, False, False, 0)
        nav.pack_end(self.btn_next, False, False, 0)
        nav.pack_end(self.btn_back, False, False, 0)
        navbar.pack_start(nav, False, False, 0)
        right.pack_start(navbar, False, False, 0)
        self._refresh_nav()

    # -- boas-vindas --
    def _page_welcome(self):
        box = _page_box("Bem-vindo ao Agbara Linux")
        box.pack_start(_label("Este assistente instala o Agbara Linux no seu computador. "
                              "Leva alguns minutos e você poderá desfazer tudo até clicar em Instalar."),
                       False, False, 0)
        art = os.path.join(ART_DIR, "welcome.png")
        if os.path.exists(art):
            try:
                pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(art, 560, 315, True)
                box.pack_start(Gtk.Image.new_from_pixbuf(pix), False, False, 6)
            except GLib.Error:
                pass
        ram = backend.ram_bytes()
        info = "Modo de inicialização: %s · Memória: %s" % (
            "UEFI" if backend.is_uefi() else "BIOS (legado)", backend.human_size(ram))
        box.pack_start(_label(info, css="hint"), False, False, 0)
        if 0 < ram < 1.5 * backend.GIB:
            box.pack_start(_label("Pouca memória: recomendamos pelo menos 2 GiB.", css="warn"),
                           False, False, 0)
        if self.dry_run:
            box.pack_start(_label("MODO DE TESTE: nada será gravado no disco.", css="warn"),
                           False, False, 0)
        return box

    # -- regiao e teclado --
    def _page_region(self):
        box = _page_box("Região e teclado")
        box.pack_start(_section("Idioma e fuso horário"), False, False, 0)
        grid = _grid()

        self.cb_locale = Gtk.ComboBoxText.new_with_entry()
        for loc in self.locales:
            self.cb_locale.append_text(loc)
        self._complete(self.cb_locale)
        self._select_text(self.cb_locale, self.locales, backend.current_locale())
        _row(grid, 0, "Idioma do sistema:", self.cb_locale)

        self.cb_tz = Gtk.ComboBoxText.new_with_entry()
        for tz in self.timezones:
            self.cb_tz.append_text(tz)
        self._complete(self.cb_tz)
        self._select_text(self.cb_tz, self.timezones, backend.current_timezone())
        _row(grid, 1, "Fuso horário:", self.cb_tz)

        box.pack_start(grid, False, False, 0)
        box.pack_start(_section("Teclado"), False, False, 0)
        grid = _grid()
        self.cb_kb = Gtk.ComboBoxText()
        for code in self.kb_codes:
            self.cb_kb.append_text("%s  [%s]" % (self.kb_layouts[code], code))
        cur_layout, cur_variant = backend.current_keyboard()
        if cur_layout in self.kb_codes:
            self.cb_kb.set_active(self.kb_codes.index(cur_layout))
        self.cb_kb.connect("changed", self._on_layout_changed)
        _row(grid, 0, "Layout do teclado:", self.cb_kb)

        self.cb_var = Gtk.ComboBoxText()
        self.cb_var.connect("changed", self._on_variant_changed)
        _row(grid, 1, "Variante:", self.cb_var)
        self._fill_variants(cur_variant)

        self.entry_kbtest = Gtk.Entry()
        self.entry_kbtest.set_placeholder_text("Digite aqui para testar o teclado")
        _row(grid, 2, "Teste de digitação:", self.entry_kbtest)
        box.pack_start(grid, False, False, 0)
        return box

    @staticmethod
    def _complete(combo):
        comp = Gtk.EntryCompletion()
        comp.set_model(combo.get_model())
        comp.set_text_column(0)
        comp.set_inline_completion(True)
        combo.get_child().set_completion(comp)

    @staticmethod
    def _select_text(combo, items, wanted):
        if wanted in items:
            combo.set_active(items.index(wanted))
        elif items:
            combo.set_active(0)

    def _selected_layout(self):
        i = self.cb_kb.get_active()
        return self.kb_codes[i] if 0 <= i < len(self.kb_codes) else ""

    def _selected_variant(self):
        i = self.cb_var.get_active()
        return self.kb_variant_codes[i] if 0 <= i < len(self.kb_variant_codes) else ""

    def _fill_variants(self, wanted=""):
        self.cb_var.remove_all()
        self.kb_variant_codes = [""]
        self.cb_var.append_text("(padrão)")
        for code, desc in self.kb_variants.get(self._selected_layout(), []):
            self.kb_variant_codes.append(code)
            self.cb_var.append_text("%s — %s" % (code, desc))
        self.cb_var.set_active(self.kb_variant_codes.index(wanted) if wanted in self.kb_variant_codes else 0)

    def _on_layout_changed(self, *_):
        self._fill_variants()
        self._apply_keyboard()

    def _on_variant_changed(self, *_):
        self._apply_keyboard()

    def _apply_keyboard(self):
        """Aplica o layout na sessao live para o usuario testar a digitacao."""
        layout = self._selected_layout()
        if not layout:
            return
        cmd = ["setxkbmap", "-layout", layout]
        if self._selected_variant():
            cmd += ["-variant", self._selected_variant()]
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    # -- disco --
    def _page_disk(self):
        box = _page_box("Disco e sistema de arquivos")
        box.set_spacing(7)               # pagina densa: precisa caber sem rolagem
        box.set_border_width(24)
        box.pack_start(_label("O Agbara Linux usa somente <b>btrfs</b>. Escolha onde instalar:",
                              markup=True), False, False, 0)

        box.pack_start(_section("Onde instalar"), False, False, 0)
        self.rb_erase = Gtk.RadioButton.new_with_label_from_widget(None, "Apagar o disco inteiro")
        self.rb_free = Gtk.RadioButton.new_with_label_from_widget(
            self.rb_erase, "Instalar ao lado de outro sistema (usar o espaço livre do disco)")
        self.rb_erase.connect("toggled", self._on_mode_toggled)
        box.pack_start(self.rb_erase, False, False, 0)
        box.pack_start(self.rb_free, False, False, 0)

        self.disk_store = Gtk.ListStore(str, str, str, str)
        self.disk_view = Gtk.TreeView(model=self.disk_store)
        for i, (title, expand) in enumerate((("Disco", True), ("Tamanho", False),
                                             ("Observação", True))):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=i + 1)
            col.set_expand(expand)
            self.disk_view.append_column(col)
        self.disk_view.get_selection().set_mode(Gtk.SelectionMode.SINGLE)
        self.disk_view.get_selection().connect("changed", self._on_disk_selected)
        scroll = Gtk.ScrolledWindow()
        scroll.set_shadow_type(Gtk.ShadowType.IN)
        scroll.set_min_content_height(70)
        scroll.add(self.disk_view)
        box.pack_start(scroll, True, True, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.disk_info = _label("", css="hint")
        row.pack_start(self.disk_info, True, True, 0)
        btn = Gtk.Button(label="Atualizar lista")
        btn.set_valign(Gtk.Align.START)
        btn.connect("clicked", lambda *_: self._refresh_disks())
        row.pack_end(btn, False, False, 0)
        box.pack_start(row, False, False, 0)

        box.pack_start(_section("Criptografia do disco"), False, False, 0)
        box.pack_start(_label("O disco é sempre criptografado (LUKS2). Esta senha será pedida toda vez "
                              "que o computador ligar. Se você a esquecer, os dados não poderão ser "
                              "recuperados."), False, False, 0)
        grid = _grid()
        self.pass1 = Gtk.Entry()
        self.pass1.set_visibility(False)
        self.pass2 = Gtk.Entry()
        self.pass2.set_visibility(False)
        grid.set_row_spacing(6)
        _row(grid, 0, "Senha de criptografia:", self.pass1)
        _row(grid, 1, "Repita a senha:", self.pass2)
        box.pack_start(grid, False, False, 0)

        box.pack_start(_section("Arquivo de swap"), False, False, 0)
        grid = _grid()
        ram_gib = int(round(backend.ram_bytes() / backend.GIB)) or 2
        self.auto_swap_gib = max(2, min(8, ram_gib))
        self.rb_swap_auto = Gtk.RadioButton.new_with_label_from_widget(
            None, "Automático (%d GiB, conforme a memória)" % self.auto_swap_gib)
        self.rb_swap_manual = Gtk.RadioButton.new_with_label_from_widget(
            self.rb_swap_auto, "Manual, em GiB (0 = sem swap):")
        self.spin_swap = Gtk.SpinButton.new_with_range(0, 64, 1)
        self.spin_swap.set_value(self.auto_swap_gib)
        self.spin_swap.set_sensitive(False)
        self.rb_swap_manual.connect(
            "toggled", lambda *_: self.spin_swap.set_sensitive(self.rb_swap_manual.get_active()))
        swap_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        swap_row.pack_start(self.rb_swap_auto, False, False, 0)
        swap_row.pack_start(self.rb_swap_manual, False, False, 0)
        swap_row.pack_start(self.spin_swap, False, False, 0)
        grid.set_row_spacing(6)
        grid.attach(swap_row, 0, 0, 2, 1)
        self.chk_rtc = Gtk.CheckButton(label="Relógio do hardware em hora local (necessário para dual boot com Windows)")
        grid.attach(self.chk_rtc, 0, 1, 2, 1)
        box.pack_start(grid, False, False, 0)
        self._refresh_disks()
        return box

    def _on_mode_toggled(self, *_):
        self._on_disk_selected()

    def _refresh_disks(self):
        previous = self._selected_disk() if self._disks_listed else None
        try:
            self.disks = backend.list_disks()
        except Exception as e:  # noqa: BLE001
            self.disks = []
            self.disk_info.set_text("Erro ao listar discos: %s" % e)
        self.geo_cache.clear()      # o particionamento pode ter mudado (GParted, falha anterior)
        self.disk_store.clear()
        for d in self.disks:
            note = "Contém o pendrive/ISO de instalação" if d.is_live else (
                "%s%s" % ("GPT" if d.pttype == "gpt" else (d.pttype or "sem tabela"),
                          " · removível" if d.removable else ""))
            self.disk_store.append([d.path, d.title(), backend.human_size(d.size), note])
        self._restore_selection(previous)

    def _restore_selection(self, previous):
        """Mantem o disco escolhido; se ele sumiu, nao seleciona outro no lugar."""
        if not self._disks_listed:
            self._disks_listed = True
            if self.disks:
                self.disk_view.set_cursor(Gtk.TreePath.new_first())
            return

        def identity(d):
            return (d.path, d.size, d.model, d.serial)

        for i, d in enumerate(self.disks):
            if previous is not None and identity(d) == identity(previous):
                self.disk_view.set_cursor(Gtk.TreePath.new_from_indices([i]))
                return
        self.disk_view.get_selection().unselect_all()
        self.disk_info.set_text("Selecione um disco.")

    def _selected_disk(self):
        model, it = self.disk_view.get_selection().get_selected()
        if it is None:
            return None
        path = model[it][0]
        return next((d for d in self.disks if d.path == path), None)

    def _geometry(self, disk):
        if disk.path not in self.geo_cache:
            self.geo_cache[disk.path] = backend.probe_geometry(disk.path)
        return self.geo_cache[disk.path]

    def _on_disk_selected(self, *_):
        d = self._selected_disk()
        if d is None:
            self.disk_info.set_text("")
            return
        lines = ["%s: %s" % (d.path, backend.human_size(d.size))]
        for p in d.parts[:6]:
            lines.append("  • %s — %s — %s" % (p.path, backend.human_size(p.size),
                                                p.label or p.fstype or "sem sistema de arquivos"))
        if len(d.parts) > 6:
            lines.append("  … e mais %d partições" % (len(d.parts) - 6))
        if self.rb_free.get_active():
            geo = self._geometry(d)
            if geo.free:
                big = max(geo.free, key=lambda r: r[1] - r[0])
                lines.append("Maior espaço livre: %s" %
                             backend.human_size((big[1] - big[0] + 1) * geo.sector_size))
            else:
                lines.append("Este disco não tem espaço livre.")
        self.disk_info.set_text("\n".join(lines))

    # -- usuario --
    def _page_user(self):
        box = _page_box("Quem vai usar este computador?")
        box.set_spacing(10)
        box.pack_start(self._avatar_button(), False, False, 0)
        grid = _grid()
        grid.set_row_spacing(8)
        grid.attach(_section("Seus dados"), 0, 0, 2, 1)
        self.e_full = Gtk.Entry()
        self.e_full.connect("changed", self._on_fullname_changed)
        _row(grid, 1, "Seu nome:", self.e_full)
        self.e_user = Gtk.Entry()
        self.e_user.connect("changed", self._on_username_changed)
        _row(grid, 2, "Nome de usuário:", self.e_user)
        grid.attach(_section("Computador"), 0, 3, 2, 1)
        self.e_host = Gtk.Entry()
        self.e_host.set_text("agbara")
        _row(grid, 4, "Nome do computador:", self.e_host)
        grid.attach(_section("Senha"), 0, 5, 2, 1)
        self.e_pw1 = Gtk.Entry()
        self.e_pw1.set_visibility(False)
        _row(grid, 6, "Senha:", self.e_pw1)
        self.e_pw2 = Gtk.Entry()
        self.e_pw2.set_visibility(False)
        _row(grid, 7, "Repita a senha:", self.e_pw2)
        box.pack_start(grid, False, False, 0)
        box.pack_start(_label("O usuário terá permissão de administrador (sudo). "
                              "A conta root fica bloqueada.", css="hint"), False, False, 0)
        return box

    @staticmethod
    def _pixbuf_from_png(data):
        loader = GdkPixbuf.PixbufLoader.new_with_type("png")
        loader.write(data)
        loader.close()
        return loader.get_pixbuf()

    def _avatar_pixbuf(self, name, username, size):
        try:
            return self._pixbuf_from_png(avatar.png(name, username, size))
        except (OSError, ValueError, subprocess.SubprocessError, GLib.Error):
            return None

    def _pencil_pixbuf(self):
        try:
            data = subprocess.run(["rsvg-convert", "-w", "28", "-h", "28"], input=PENCIL_SVG,
                                  stdout=subprocess.PIPE, check=True, timeout=30).stdout
            return self._pixbuf_from_png(data)
        except (OSError, subprocess.SubprocessError, GLib.Error):
            return None

    def _avatar_button(self):
        """A foto atual, centralizada, com um lapis no canto; o clique abre as opcoes."""
        self.avatar_image = Gtk.Image()
        overlay = Gtk.Overlay()
        overlay.add(self.avatar_image)
        pencil = Gtk.Image()
        pix = self._pencil_pixbuf()
        if pix:
            pencil.set_from_pixbuf(pix)
        pencil.set_halign(Gtk.Align.END)
        pencil.set_valign(Gtk.Align.END)
        overlay.add_overlay(pencil)
        btn = Gtk.Button()
        btn.set_name("avatar-edit")
        btn.set_tooltip_text("Alterar foto de perfil")
        btn.set_halign(Gtk.Align.CENTER)
        btn.add(overlay)
        btn.connect("clicked", self._on_edit_avatar)
        self._update_avatar()
        return btn

    def _update_avatar(self, username=""):
        pix = self._avatar_pixbuf(self.avatar, username, 96)
        if pix:
            self.avatar_image.set_from_pixbuf(pix)

    def _avatar_dialog(self):
        """Janela com as opcoes; cada botao responde com o indice da foto em self.avatar_names."""
        self.avatar_names = [""] + avatar.presets()
        dlg = Gtk.Dialog(title="Foto de perfil", transient_for=self.win, modal=True)
        dlg.set_resizable(False)
        dlg.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        grid = _grid()
        grid.set_name("avatar-options")
        grid.set_row_spacing(10)
        grid.set_column_spacing(10)
        grid.set_border_width(20)
        for i, name in enumerate(self.avatar_names):
            btn = Gtk.Button()
            btn.set_tooltip_text(name[3:].replace("-", " ").capitalize() if name else "Iniciais")
            image = Gtk.Image()
            pix = self._avatar_pixbuf(name, self.e_user.get_text(), 80)
            if pix:
                image.set_from_pixbuf(pix)
            btn.add(image)
            if name == self.avatar:
                btn.get_style_context().add_class("selected")
            btn.connect("clicked", lambda _b, n=i: dlg.response(n))
            grid.attach(btn, i % 3, i // 3, 1, 1)
        dlg.get_content_area().add(grid)
        return dlg

    def _on_edit_avatar(self, *_):
        dlg = self._avatar_dialog()
        dlg.show_all()
        choice = dlg.run()           # respostas negativas = cancelar/fechar
        dlg.destroy()
        if 0 <= choice < len(self.avatar_names):
            self.avatar = self.avatar_names[choice]
            self._update_avatar(self.e_user.get_text())

    def _on_fullname_changed(self, *_):
        if self.username_touched:
            return
        self._suggesting = True
        self.e_user.set_text(backend.suggest_username(self.e_full.get_text()))
        self._suggesting = False

    def _on_username_changed(self, *_):
        self._update_avatar(self.e_user.get_text())
        if not self._suggesting:
            self.username_touched = True

    # -- resumo --
    def _page_summary(self):
        box = _page_box("Revise antes de instalar")
        box.pack_start(_label("Confira as escolhas abaixo. Nada é gravado no disco até você "
                              "clicar em Instalar.", css="hint"), False, False, 0)
        self.summary_grid = _grid()
        self.summary_grid.set_row_spacing(16)
        self.summary_grid.set_column_spacing(36)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.get_style_context().add_class("card")
        card.set_valign(Gtk.Align.START)               # altura natural: nao estica ate o rodape
        card.pack_start(self.summary_grid, False, False, 0)
        box.pack_start(card, False, False, 0)
        self.summary_warn = _label("", css="warn")
        box.pack_start(self.summary_warn, False, False, 0)
        return box

    # -- instalacao --
    def _page_install(self):
        box = _page_box("Instalando o Agbara Linux…")
        self.slide_image = Gtk.Image()
        box.pack_start(self.slide_image, True, True, 0)
        self.progress = Gtk.ProgressBar()
        self.progress.set_show_text(True)
        box.pack_start(self.progress, False, False, 0)
        self.status = _label("Preparando…", css="hint")
        box.pack_start(self.status, False, False, 0)
        exp = Gtk.Expander(label="Detalhes")
        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_monospace(True)
        self.log_view.set_cursor_visible(False)
        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(160)
        scroll.add(self.log_view)
        exp.add(scroll)
        box.pack_start(exp, False, False, 0)
        return box

    # -- concluido --
    def _page_finish(self):
        box = _page_box("Instalação concluída")
        self.finish_label = _label("", markup=True)
        box.pack_start(self.finish_label, False, False, 0)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.btn_reboot = Gtk.Button(label="Reiniciar agora")
        self.btn_reboot.get_style_context().add_class("suggested-action")
        self.btn_reboot.connect("clicked", self._on_reboot)
        self.btn_keep = Gtk.Button(label="Continuar testando")
        self.btn_keep.connect("clicked", lambda *_: Gtk.main_quit())
        row.pack_start(self.btn_reboot, False, False, 0)
        row.pack_start(self.btn_keep, False, False, 0)
        box.pack_start(row, False, False, 12)
        return box

    # ------------------------------------------------------------------ navegacao
    def _refresh_nav(self):
        key = PAGES[self.step][0]
        for i, lbl in enumerate(self.step_labels):
            ctx = lbl.get_style_context()
            for c in ("step-current", "step-done"):
                ctx.remove_class(c)
            if i == self.step:
                ctx.add_class("step-current")
            elif i < self.step:
                ctx.add_class("step-done")
        self.stack.set_visible_child_name(key)
        busy = key in ("install", "finish")
        self.btn_back.set_visible(not busy and self.step > 0)
        self.btn_cancel.set_visible(key != "finish" and not self.installing)
        self.btn_next.set_visible(not busy)
        self.btn_next.set_label("Instalar" if key == "summary" else "Avançar")
        ctx = self.btn_next.get_style_context()
        if key == "summary":
            ctx.remove_class("primary")
            ctx.add_class("danger")
        else:
            ctx.remove_class("danger")
            ctx.add_class("primary")

    def _on_back(self, *_):
        self.msg.set_text("")
        if self.step > 0:
            self.step -= 1
            self._refresh_nav()

    def _on_next(self, *_):
        key = PAGES[self.step][0]
        err = getattr(self, "_validate_" + key, lambda: None)()
        self.msg.set_text(err or "")
        if err:
            return
        if key == "summary":
            self._confirm_and_install()
            return
        self.step += 1
        if PAGES[self.step][0] == "summary":
            self._enter_summary()
        self._refresh_nav()

    # ------------------------------------------------------------------ validacao
    def _validate_region(self):
        if self.cb_locale.get_active_text() not in self.locales:
            return "Escolha um idioma da lista."
        if self.cb_tz.get_active_text() not in self.timezones:
            return "Escolha um fuso horário da lista."
        if not self._selected_layout():
            return "Escolha o layout do teclado."
        return None

    def _validate_disk(self):
        disk = self._selected_disk()
        if disk is None:
            return "Selecione um disco."
        if disk.is_live:
            return "Este disco contém o pendrive/ISO de instalação. Escolha outro disco."
        err = backend.validate_passphrase(self.pass1.get_text(), self.pass2.get_text())
        if err:
            return err
        uefi = backend.is_uefi()
        swap = self._swap_gib()
        try:
            if self.rb_erase.get_active():
                needed = backend.min_erase_size(swap)
                if disk.size < needed:
                    return "O disco é pequeno demais: são necessários pelo menos %s%s." % (
                        backend.human_size(needed), " (incluindo o swap)" if swap else "")
                self.layout = backend.make_erase_layout(disk.path, uefi, True)
            else:
                self.layout = backend.make_free_layout(disk, self._geometry(disk), uefi, True, swap)
        except backend.LayoutError as e:
            return str(e)
        return None

    def _swap_gib(self):
        return self.auto_swap_gib if self.rb_swap_auto.get_active() else self.spin_swap.get_value_as_int()

    def _validate_user(self):
        for err in (backend.validate_fullname(self.e_full.get_text()),
                    backend.validate_username(self.e_user.get_text()),
                    backend.validate_hostname(self.e_host.get_text()),
                    backend.validate_password(self.e_pw1.get_text(), self.e_pw2.get_text())):
            if err:
                return err
        return None

    # ------------------------------------------------------------------ resumo / instalacao
    def _build_plan(self):
        disk = self._selected_disk()
        return backend.Plan(
            disk=disk,
            mode="erase" if self.rb_erase.get_active() else "free",
            uefi=backend.is_uefi(),
            encrypt=True,
            layout=self.layout,
            locale=self.cb_locale.get_active_text(),
            timezone=self.cb_tz.get_active_text(),
            kb_layout=self._selected_layout(),
            kb_variant=self._selected_variant(),
            hostname=self.e_host.get_text().strip(),
            username=self.e_user.get_text().strip(),
            fullname=self.e_full.get_text().strip(),
            swap_gib=self._swap_gib(),
            avatar=self.avatar,
            rtc_local=self.chk_rtc.get_active(),
            passphrase=self.pass1.get_text(),
            password=self.e_pw1.get_text())

    def _enter_summary(self):
        self.plan = self._build_plan()
        for child in self.summary_grid.get_children():
            self.summary_grid.remove(child)
        for i, (k, v) in enumerate(backend.describe_plan(self.plan)):
            key = _label(k, wrap=False, css="summary-key")
            key.set_yalign(0)
            val = _label(v, css="summary-val")
            val.set_selectable(True)
            val.set_hexpand(True)
            self.summary_grid.attach(key, 0, i, 1, 1)
            self.summary_grid.attach(val, 1, i, 1, 1)
        self.summary_grid.show_all()      # widgets criados depois do show_all precisam ser exibidos
        if self.plan.mode == "erase":
            self.summary_warn.set_text("Atenção: TODOS os dados de %s serão apagados." %
                                       self.plan.disk.path)
        else:
            self.summary_warn.set_text("As partições existentes serão preservadas; só o espaço "
                                       "livre será usado.")

    def _dialog(self, kind, buttons, text, secondary=""):
        dlg = Gtk.MessageDialog(transient_for=self.win, flags=0, message_type=kind,
                                buttons=buttons, text=text)
        if secondary:
            dlg.format_secondary_text(secondary)
        resp = dlg.run()
        dlg.destroy()
        return resp

    def _confirm_and_install(self):
        if self.plan.mode == "erase":
            sec = "Todos os dados de %s serão apagados permanentemente." % self.plan.disk.title()
        else:
            sec = "O Agbara Linux será gravado no espaço livre de %s." % self.plan.disk.title()
        resp = self._dialog(Gtk.MessageType.WARNING, Gtk.ButtonsType.YES_NO,
                            "Iniciar a instalação?", sec)
        if resp != Gtk.ResponseType.YES:
            return
        self.step = PAGES.index(next(p for p in PAGES if p[0] == "install"))
        self.installing = True
        self._refresh_nav()
        self._start_slides()
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        """Roda o processo auxiliar (root) e repassa as mensagens dele para a interface."""
        self.worker_finished = False
        finished = False    # local: nao depende de a thread da interface ja ter tratado a mensagem
        cmd = [sys.executable or "/usr/bin/python3", SCRIPT, "--worker"]
        if self.dry_run:
            cmd.append("--dry-run")
        elif os.geteuid() != 0:
            cmd = ["sudo", "-n"] + cmd
        err = ""
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, bufsize=1)
            p.stdin.write(json.dumps(backend.plan_to_dict(self.plan)) + "\n")
            p.stdin.close()
            for line in p.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    msg = {"log": line.rstrip()}
                if "done" in msg or "error" in msg:
                    finished = True
                GLib.idle_add(self._on_message, msg)
            code = p.wait()
            err = p.stderr.read().strip()
            p.stdout.close()
            p.stderr.close()
        except OSError as e:
            GLib.idle_add(self._on_message, {"error": "Não consegui iniciar a instalação: %s" % e})
            return
        if not finished:
            GLib.idle_add(self._on_message, {"error": "O processo de instalação terminou "
                                             "inesperadamente (código %s). %s" % (code, err[-400:])})

    def _on_message(self, msg):
        """Mensagem do processo auxiliar (executa na thread da interface)."""
        if "log" in msg:
            self._append_log(msg["log"])
        elif "progress" in msg:
            self._set_progress(msg["progress"][0], msg["progress"][1])
        elif msg.get("done"):
            self.worker_finished = True
            self._done(None)
        elif "error" in msg:
            self.worker_finished = True
            self._done(msg["error"])
        return False

    def _append_log(self, line):
        buf = self.log_view.get_buffer()
        buf.insert(buf.get_end_iter(), line + "\n")
        mark = buf.create_mark(None, buf.get_end_iter(), False)
        self.log_view.scroll_mark_onscreen(mark)
        return False

    def _set_progress(self, frac, text):
        self.progress.set_fraction(frac)
        self.progress.set_text("%d%%" % int(frac * 100))
        if text:
            self.status.set_text(text)
        return False

    def _start_slides(self):
        self._show_slide()
        if len(self.slides) > 1:
            GLib.timeout_add_seconds(12, self._next_slide)

    def _show_slide(self):
        if not self.slides:
            return
        try:
            pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(self.slides[self.slide_index], 560, 350, True)
            self.slide_image.set_from_pixbuf(pix)
        except GLib.Error:
            pass

    def _next_slide(self):
        if not self.installing:
            return False
        self.slide_index = (self.slide_index + 1) % len(self.slides)
        self._show_slide()
        return True

    def _done(self, error):
        self.installing = False
        if error is None:
            self.finished_ok = True
            self.step = len(PAGES) - 1
            self.finish_label.set_markup(
                "O Agbara Linux foi instalado.\nRetire o pendrive e reinicie para usar o sistema novo."
                if not self.dry_run else "Teste concluído (nenhuma alteração foi feita no disco).")
            self._refresh_nav()
        else:
            self._dialog(Gtk.MessageType.ERROR, Gtk.ButtonsType.CLOSE, "A instalação falhou",
                         "%s\n\nO registro completo está em %s." % (error, backend.LOG_PATH))
            # volta a tela de disco: o plano antigo nao vale mais e precisa ser refeito
            self.disk_touched = self.disk_touched or not self.dry_run
            self.plan = self.layout = None
            self.step = PAGES.index(next(p for p in PAGES if p[0] == "disk"))
            self._refresh_disks()
            self.msg.set_text("Confira o disco selecionado antes de continuar.")
            self._refresh_nav()
        return False

    def _on_reboot(self, *_):
        if subprocess.call(["systemctl", "reboot"]) != 0:      # sessao live: sudo sem senha
            subprocess.Popen(["sudo", "-n", "systemctl", "reboot"])

    def _on_delete(self, *_):
        if self.installing:
            self._dialog(Gtk.MessageType.INFO, Gtk.ButtonsType.OK, "Instalação em andamento",
                         "Aguarde a conclusão para não deixar o sistema pela metade.")
            return True
        if self.finished_ok:
            return False
        warning = ("A instalação falhou e o disco pode ter sido alterado."
                   if self.disk_touched else "Nada foi gravado no disco até agora.")
        resp = self._dialog(Gtk.MessageType.QUESTION, Gtk.ButtonsType.YES_NO,
                            "Sair do instalador?", warning)
        return resp != Gtk.ResponseType.YES

    def show(self):
        self.win.show_all()
        self._refresh_nav()   # show_all reexibe widgets que devem ficar ocultos


def run(dry_run=False):
    app = InstallerApp(dry_run=dry_run)
    app.show()
    Gtk.main()
