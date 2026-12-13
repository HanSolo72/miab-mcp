# Contributing to MIAB-MCP

Use GitHub Issues to report bugs or discuss larger changes. Include the MIAB-MCP, Mail-in-a-Box and Roundcube versions, the expected and observed behavior, and steps to reproduce it. Use example hostnames and synthetic mailbox data. Report potential vulnerabilities privately according to the [security policy](SECURITY.md).

For code changes, work in a Python 3.10 virtual environment and run the test suites relevant to your change.

```bash
python3.10 -m venv .venv
. .venv/bin/activate
python -m pip install --require-hashes -r requirements.txt
python -m unittest discover -s tests
```

In the pull request, summarize the behavior change and checks you ran. Update the [MCP tool reference](docs/mcp-tools.md) when a tool's public contract changes. Update both [operator guides](INSTALL.md) and [German operator guides](INSTALL.de.md) for installation changes.

Translation corrections are welcome as pull requests. The [language guide](docs/i18n.md#adding-a-language) lists the catalogs and checks.

To build the installation archive, checksum and standalone installer in `dist/`, run `python tools/build_release.py` from the repository root.

The project is dedicated under [CC0 1.0 Universal](LICENSE).
