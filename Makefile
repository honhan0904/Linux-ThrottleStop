.PHONY: deb app deb-app check smoke ui-sim run-sim install uninstall clean

FLET_VERSION ?= 0.28.3

check:          ## syntax check + simulated CLI self-test (no hardware access)
	python3 -m py_compile tslinux.py ui/main.py
	TSLINUX_CONFIG=/tmp/tslinux-check.json python3 tslinux.py status --simulate

smoke: check    ## build every Material 3 screen and fire every control (real Flet if installed, else a stand-in)
	python3 tests/smoke_ui.py

ui-sim:         ## open the Material 3 UI with a simulated i7-8750H (pip install flet==$(FLET_VERSION))
	TSLINUX_SIMULATE=1 TSLINUX_CONFIG=/tmp/tslinux-sim.json python3 ui/main.py

run-sim:        ## open the old Tk UI with a simulated CPU
	python3 tslinux.py gui-tk --simulate

app:            ## bundle the Material 3 app with Flutter: ui/build/linux/tslinux (needs flet[all], see README)
	cp tslinux.py ui/tslinux.py
	cd ui && flet build linux --project tslinux --product TSLinux --org io.github.honhan0904 \
	    --description "ThrottleStop-style CPU tuning for Linux" \
	    --build-version $$(sed -n 's/^VERSION = "\(.*\)"/\1/p' ../tslinux.py)
	rm -f ui/tslinux.py

deb:            ## dist/tslinux_<version>_all.deb (no bundled app)
	./build-deb.sh

deb-app: app    ## dist/tslinux_<version>_amd64.deb with the bundled Material 3 app
	BUNDLE=ui/build/linux ./build-deb.sh

install:
	sudo ./install.sh

uninstall:
	sudo ./install.sh --uninstall

clean:
	rm -rf build dist __pycache__ ui/__pycache__ tests/__pycache__ ui/build ui/tslinux.py
