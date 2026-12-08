.PHONY: deb check run-sim install uninstall clean

deb:            ## build dist/tslinux_<version>_all.deb
	./build-deb.sh

check:          ## syntax check + simulated self-test (no hardware access)
	python3 -m py_compile tslinux.py
	TSLINUX_CONFIG=/tmp/tslinux-check.json python3 tslinux.py status --simulate

run-sim:        ## open the GUI with a simulated i7-8750H
	python3 tslinux.py gui --simulate

install:
	sudo ./install.sh

uninstall:
	sudo ./install.sh --uninstall

clean:
	rm -rf build dist __pycache__
