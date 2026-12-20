# Agbara Linux - build

Distribuição minimalista baseada no **Debian Sid**, com **XFCE** refinado, tema escuro
**Arc-Dark** e ícones **Papirus Nord**. O nome vem do iorubá; a logo é o *Ọ̀pẹ̀lẹ̀*, a corrente de adivinhação de Ifá.

**Baixar a ISO pronta:** https://ogoncas.github.io/agbara-linux/ (código-fonte da página: [ogoncas/agbara-linux](https://github.com/ogoncas/agbara-linux)).

Este repositório contém a **configuração de build** da ISO.

## O que vem na ISO

- Debian Sid (unstable), instalação enxuta (sem pacotes recomendados)
- XFCE com o menu padrão e o compositor do XFWM4 (sem Whisker Menu, sem Picom)
- Tema GTK Arc-Dark, ícones Papirus-Dark com pastas Nord
- LightDM com o mesmo tema; terminal com esquema Arc-Dark
- Thunar com plugins (arquivos compactados, tags de mídia, miniaturas extras), bash-completion,
  xfce4-screensaver, MenuLibre e Mugshot
- Rofi (tema Arc-Dark próprio): `Super + D` abre o lançador
- Instalador Calamares com a identidade visual do Agbara
- Chromium, Flatpak com Flathub habilitado, `xfce-store`
- Menu de boot (GRUB-EFI e syslinux) com a marca Agbara

## Como gerar a ISO

Requisitos: máquina x86_64 com Docker (ou Debian/Ubuntu com root), uns 15 GB livres e internet.

Com Docker (qualquer distribuição):

```bash
git clone https://github.com/ogoncas/agbara-linux-build.git
cd agbara-linux-build
sudo docker run --rm -it --privileged -v "$PWD":/work:Z -w /work debian:sid ./build.sh
```

Direto em Debian/Ubuntu:

```bash
sudo ./build.sh
```

A ISO (`agbara-linux-amd64.hybrid.iso`) aparece na pasta do projeto; o log fica em `build.log`.
O `:Z` do volume só é necessário com SELinux (Fedora, openSUSE etc.).

## Estrutura

```
auto/config                    parâmetros do lb config (Sid, amd64, UEFI+BIOS, pt_BR)
build.sh                       instala dependências e roda lb clean/config/build
config/package-lists/          pacotes da ISO
config/archives/               pin que bloqueia Cinnamon/GNOME como dependências
config/hooks/normal/           hooks de build (identidade, ícones Nord, Flathub, Calamares,
                               repositório agbara-apt, menus de boot)
config/includes.chroot/        arquivos copiados para o sistema:
  etc/calamares/branding/        branding, slideshow e QSS Arc-Dark do instalador
  etc/skel/.config/              painel, xfwm4, rofi, fastfetch e terminal do usuário
  etc/lightdm/                   tela de login
  usr/local/sbin/agbara-postinstall   limpeza no primeiro boot do sistema instalado
  usr/share/agbara/art/          artes em SVG (logo, wallpaper, slides, boot)
```

## Notas

- Sessão live: usuário `agbara`, senha `live`.
- Depois de instalar, o primeiro boot remove o instalador, ajusta os repositórios do Sid
  e finaliza a configuração dos pacotes (`dpkg --configure -a`).
- O pacote `xfce-store` vem do repositório `https://ogoncas.github.io/agbara-apt/`.

## Licença

Copyright (C) 2026 ogoncas

Este projeto é software livre: você pode redistribuí-lo e/ou modificá-lo sob os termos da
GNU General Public License, publicada pela Free Software Foundation, na versão 3 da Licença
ou (a seu critério) qualquer versão posterior (**GPL-3.0-or-later**). O texto completo está
no arquivo [LICENSE](LICENSE).

Isso vale para os arquivos deste repositório: scripts, hooks, configurações, temas e as
artes do sistema, incluindo a logo do Ọ̀pẹ̀lẹ̀. Este programa é distribuído na esperança de que
seja útil, mas **SEM NENHUMA GARANTIA**; veja a licença para os detalhes.

A ISO gerada reúne pacotes de terceiros (Debian, kernel, firmware não livre de
`non-free-firmware`, Chromium e outros), cada um com a sua própria licença.

## Créditos

Debian, live-build, XFCE, Calamares, Rofi, Chromium e Flatpak pertencem aos seus autores.
Os temas **Arc-theme** e **Papirus** são GPL-3.0.
