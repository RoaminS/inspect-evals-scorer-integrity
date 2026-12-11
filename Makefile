.PHONY: reproduce

# One command: regression checks on the real upstream code, controller,
# witnesses, mutants; writes results/ and SHOWCASE_MANIFEST.json.
reproduce:
	./reproduce.sh
