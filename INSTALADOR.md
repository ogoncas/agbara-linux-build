# Instalador do Agbara Linux (GTK3)

Substitui o Calamares. Código em `config/includes.chroot/usr/lib/agbara-installer/`:

| Arquivo | Função |
|---|---|
| `backend.py` | Tudo que mexe em disco/sistema. Sem GTK; testável em `--dry-run`. |
| `ui.py` | Interface GTK3 (boas-vindas, região, disco, usuário, resumo, instalação, fim). |
| `agbara-installer` | Ponto de entrada (`--dry-run` para testar sem gravar nada; `--worker` é interno). |

**Dois processos:** a interface roda como o **usuário da sessão** (tema, ícones e carregadores de imagem funcionam
como em qualquer app; o GTK como root falha com os carregadores SVG em sandbox). Ao clicar em *Instalar*, ela inicia
`sudo -n agbara-installer --worker` (root, sem GTK), manda o plano em JSON pelo stdin e recebe o progresso em JSON
linha a linha. Se a janela fechar, a instalação continua. Na sessão live o `sudo` não pede senha.

Log: `/tmp/agbara-installer.log` (copiado para `/var/log/agbara-installer.log` no sistema instalado).
Senhas só trafegam pelo stdin do worker e nunca vão para o log nem para a interface.

## O que ele faz

* **Somente btrfs.** Subvolumes `@`, `@home`, `@log`, `@cache` (+ `@swap`), `compress=zstd:3`, `noatime`,
  `discard=async` em SSD. `/boot` em partição btrfs separada (o GRUB lê sem desbloquear o LUKS) e a ESP em FAT32
  (exigência do UEFI).
* **Criptografia obrigatória** (LUKS2): a senha é pedida a cada inicialização.
* **Foto de perfil**: opções prontas ou as iniciais do usuário. Não há login automático.
* **Swap em arquivo** (automático ou manual) no subvolume `@swap` (`btrfs filesystem mkswapfile`). Hibernação não é configurada.
* **Dois modos de disco:** apagar o disco inteiro (GPT novo: bios_grub + EFI + /boot + raiz) ou usar o **espaço livre**
  de um disco GPT (reaproveita a ESP existente; ideal para dual boot — o `os-prober` já vem ligado).
* UEFI e BIOS (legado). O disco da ISO/pendrive de instalação não pode ser escolhido.
* Copia o sistema com `rsync` a partir do `filesystem.squashfs`, configura (fstab/crypttab, locale, fuso, teclado,
  usuário, hostname), remove o `live-boot`/`live-config`, gera o initramfs e instala o GRUB.

## Testes

```
python3 -m unittest discover -s tests -v      # lógica, layouts, ordem dos comandos, senhas fora do log
./config/includes.chroot/usr/lib/agbara-installer/agbara-installer --dry-run   # UI real, sem gravar
```

Os testes automáticos não gravam em disco nem abrem GTK de verdade. **Antes de usar em hardware, teste a ISO numa VM**
(com disco virtual vazio) nestes cenários: UEFI (sempre com criptografia) · foto de perfil na tela de login · BIOS · espaço livre ao lado
de outro sistema · com e sem swap · Secure Boot ligado · falha no meio da instalação seguida de nova tentativa (conferir o disco
selecionado e o plano refeito).

## Limitações conhecidas

* Interface só em português do Brasil.
* O modo "espaço livre" não redimensiona partições (reduza antes pelo GParted/Windows) e exige disco GPT.
* Sem LVM, RAID ou particionamento manual.
