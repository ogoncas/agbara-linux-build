# -*- coding: utf-8 -*-
"""Fotos de perfil: opcoes prontas (SVG) ou as iniciais do nome de usuario, nas cores do Arc-Dark."""

import glob
import os
import re
import subprocess
from xml.sax.saxutils import escape

# Relativo a este arquivo: vale no sistema (/usr/lib -> /usr/share) e rodando direto do projeto.
PRESET_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(__file__)),
                                           "../../share/agbara-installer/avatars"))
SIZE = 256
BACKGROUND, FOREGROUND = "#5294e2", "#ffffff"


def presets(directory: str = PRESET_DIR) -> list:
    """Nomes (sem extensao) das fotos prontas."""
    return sorted(os.path.basename(p)[:-4] for p in glob.glob(os.path.join(directory, "*.svg")))


def initials(username: str) -> str:
    """'ana.souza' -> AS; 'mateus' -> MA."""
    parts = [p for p in re.split(r"[._-]+", username.strip()) if p]
    if not parts:
        return "?"
    text = parts[0][0] + parts[1][0] if len(parts) > 1 else parts[0][:2]
    return text.upper()


def svg(name: str, username: str, directory: str = PRESET_DIR) -> bytes:
    """SVG da foto escolhida; name vazio gera as iniciais."""
    if name:
        if name not in presets(directory):      # o processo root so le as fotos conhecidas
            raise ValueError("Foto de perfil desconhecida: %r" % name)
        with open(os.path.join(directory, name + ".svg"), "rb") as f:
            return f.read()
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256">'
            '<rect width="256" height="256" fill="%s"/>'
            '<text x="128" y="161" text-anchor="middle" font-family="Noto Sans, sans-serif" '
            'font-size="92" font-weight="bold" fill="%s">%s</text></svg>'
            % (BACKGROUND, FOREGROUND, escape(initials(username)))).encode("utf-8")


def png(name: str, username: str, size: int = SIZE, directory: str = PRESET_DIR) -> bytes:
    return subprocess.run(["rsvg-convert", "-w", str(size), "-h", str(size)],
                          input=svg(name, username, directory), stdout=subprocess.PIPE,
                          check=True, timeout=30).stdout
