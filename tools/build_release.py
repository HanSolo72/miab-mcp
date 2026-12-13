"""Build the release archive, SHA-256 checksum and standalone installer."""

import gzip
import hashlib
import io
import tarfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
VERSION_PATH = "roundcube/miab_mcp/VERSION"
VERSION = (ROOT / VERSION_PATH).read_text(encoding="ascii").strip()
NAME = f"miab-mcp-{VERSION}"
FILES = (
    "LICENSE",
    "README.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "RELEASE_NOTES.md",
    "INSTALL.de.md",
    "INSTALL.md",
    "OAUTH.de.md",
    "OAUTH.md",
    "docs/architecture.md",
    "examples/config.example.json",
    "docs/mcp-tools.md",
    "docs/i18n.md",
    "deploy/miab-mcp.service",
    "deploy/miab-mcp-oauth.service",
    "oauth.sh",
    "install.sh",
    "setup.sh",
    "miab_mcp/__init__.py",
    "miab_mcp/accounts.py",
    "miab_mcp/attachments.py",
    "miab_mcp/configure.py",
    "miab_mcp/drafts.py",
    "miab_mcp/grants.py",
    "miab_mcp/i18n.py",
    "miab_mcp/mailbox.py",
    "miab_mcp/pdf_text.py",
    "miab_mcp/messages.json",
    "miab_mcp/roundcube.py",
    "miab_mcp/oauth.py",
    "miab_mcp/oauth_protocol.py",
    "miab_mcp/oauth_store.py",
    "tools/configure_oauth_proxy.py",
    "tools/check_oauth_https.py",
    "miab_mcp/server.py",
    "miab_mcp/settings.py",
    "miab_mcp/submission.py",
    "roundcube.sh",
    VERSION_PATH,
    "roundcube/miab_mcp/miab_mcp.php",
    "roundcube/miab_mcp/miab_mcp.js",
    "roundcube/miab_mcp/miab_mcp.css",
    "roundcube/miab_mcp/localization/bg_BG.inc",
    "roundcube/miab_mcp/localization/cs_CZ.inc",
    "roundcube/miab_mcp/localization/da_DK.inc",
    "roundcube/miab_mcp/localization/de_DE.inc",
    "roundcube/miab_mcp/localization/el_GR.inc",
    "roundcube/miab_mcp/localization/en_US.inc",
    "roundcube/miab_mcp/localization/es_ES.inc",
    "roundcube/miab_mcp/localization/et_EE.inc",
    "roundcube/miab_mcp/localization/fi_FI.inc",
    "roundcube/miab_mcp/localization/fr_FR.inc",
    "roundcube/miab_mcp/localization/hr_HR.inc",
    "roundcube/miab_mcp/localization/hu_HU.inc",
    "roundcube/miab_mcp/localization/it_IT.inc",
    "roundcube/miab_mcp/localization/ka_GE.inc",
    "roundcube/miab_mcp/localization/lt_LT.inc",
    "roundcube/miab_mcp/localization/lv_LV.inc",
    "roundcube/miab_mcp/localization/nb_NO.inc",
    "roundcube/miab_mcp/localization/nl_NL.inc",
    "roundcube/miab_mcp/localization/pl_PL.inc",
    "roundcube/miab_mcp/localization/pt_BR.inc",
    "roundcube/miab_mcp/localization/pt_PT.inc",
    "roundcube/miab_mcp/localization/ro_RO.inc",
    "roundcube/miab_mcp/localization/ru_RU.inc",
    "roundcube/miab_mcp/localization/sk_SK.inc",
    "roundcube/miab_mcp/localization/sv_SE.inc",
    "roundcube/miab_mcp/localization/tr_TR.inc",
    "tools/configure_roundcube.py",
    "requirements.in",
    "requirements.txt",
    "tests/fixtures/oauth-v1.0.0.sql",
    "tests/test_credential_migration.py",
    "tests/test_legacy_scrub.py",
    "tests/test_mailbox.py",
    "tests/test_roundcube_config.py",
    "tests/test_oauth.py",
    "tests/test_i18n.py",
    "tests/test_oauth_proxy.py",
    "tests/test_oauth_https.py",
    "tests/test_oauth_activation.sh",
    "tests/test_roundcube_folders.cjs",
    "tests/test_roundcube_plugin.php",
)


def build() -> None:
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    archive_path = output / f"{NAME}.tar.gz"
    with archive_path.open("wb") as stream:
        with gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as archive:
                for path in FILES:
                    data = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
                    info = tarfile.TarInfo(f"{NAME}/{path}")
                    info.size = len(data)
                    info.mode = 0o755 if path in ("install.sh", "setup.sh", "roundcube.sh", "oauth.sh") else 0o644
                    archive.addfile(info, io.BytesIO(data))

    checksum = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    archive_path.with_suffix(archive_path.suffix + ".sha256").write_text(
        f"{checksum}  {archive_path.name}\n", encoding="ascii", newline="\n",
    )
    (output / "setup.sh").write_bytes((ROOT / "setup.sh").read_bytes().replace(b"\r\n", b"\n"))
    print(f"{archive_path}\nSHA-256 {checksum}")


if __name__ == "__main__":
    build()
