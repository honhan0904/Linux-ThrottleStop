# TSLinux 1.4: ThrottleStop cho Linux (tối ưu cho i7-8750H)

Công cụ chỉnh CPU Intel làm theo ThrottleStop 9.7.3, có **giao diện Material 3** (Flet, chạy trên Flutter của Google): Navigation Rail, các thẻ Card, Switch, Slider, biểu đồ, giao diện sáng/tối theo hệ thống và màu chủ đạo chọn được. Tính năng gồm undervolt (FIVR), power limit, BD PROCHOT, clock modulation, khóa xung, Speed Shift, Power Saver, theo dõi xung nhịp, nhiệt độ, điện áp, GPU và pin, alarm, hotkey, log và TS Bench.

Giao diện có 9 trang: **Tổng quan**, **Điều chỉnh**, **Undervolt** (FIVR, Turbo/Cache Ratio, Speed Shift Min/Max), **Power Limit** (PL1/PL2, MMIO, PP0, PL4, TCC, cTDP, power plan), **Voltage** (bảng VID và biểu đồ), **Limits**, **C-States**, **TS Bench** và **Cài đặt**. Giao diện Tk cũ vẫn còn, chạy bằng `tslinux gui-tk`, dùng khi không có giao diện Material 3.

## Cài đặt

**Từ bản phát hành:** trong mục [Releases](../../releases) hoặc Actions có hai loại gói:
- `tslinux_<version>_amd64.deb`: **khuyên dùng**, có sẵn ứng dụng Material 3 đã đóng gói (Flutter và Python bên trong), không cần cài thêm gì.
- `tslinux_<version>_all.deb`: bản nhẹ, chỉ có giao diện Tk. Giao diện Material 3 sẽ tự dùng nếu máy đã cài `sudo pip install flet==0.28.3`.

```bash
sudo apt install ./tslinux_1.4.0_amd64.deb
tslinux-gui                                  # hoặc mở "TSLinux" trong menu
```

**Không dùng .deb (Fedora, Arch, …):** `sudo ./install.sh`, cần python3 cùng với Flet (`sudo pip install flet==0.28.3`) hoặc tkinter. Gỡ bằng `sudo ./install.sh --uninstall`.

| Lệnh | Tác dụng |
|---|---|
| `sudo tslinux status` | In trạng thái CPU |
| `sudo tslinux apply --profile 2` | Áp dụng profile 2 một lần (`--no-fivr` để bỏ qua undervolt) |
| `sudo systemctl enable --now tslinux` | Chạy nền: áp dụng khi boot và áp lại định kỳ. Cần bật *Options → Áp dụng khi boot* |

Cấu hình lưu tại `/etc/tslinux/config.json`.

## Build từ mã nguồn

```bash
git clone https://github.com/honhan0904/Linux-ThrottleStop.git
cd Linux-ThrottleStop
make check      # kiểm tra cú pháp và tự test CLI với CPU giả lập
make smoke      # dựng mọi trang Material 3 và bấm thử mọi nút (dùng Flet thật nếu đã cài)
make deb        # dist/tslinux_<version>_all.deb (chỉ cần dpkg-deb)
```

**Chạy thử giao diện Material 3 trên máy của bạn:**
```bash
pip install flet==0.28.3
make ui-sim                       # CPU i7-8750H giả lập, không cần root
sudo -E python3 ui/main.py        # CPU thật (cần root và module msr)
```

**Đóng gói ứng dụng Material 3 thành file chạy độc lập** (giống bản trong gói `_amd64.deb`):
```bash
sudo apt install clang cmake ninja-build pkg-config libgtk-3-dev liblzma-dev libstdc++-12-dev \
                 libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev
pip install "flet[all]==0.28.3"
make deb-app    # flet build linux -> ui/build/linux/tslinux, rồi dist/tslinux_<version>_amd64.deb
```
Lần đầu chạy, `flet build` tự tải Flutter SDK về (khoảng 1 GB).

**Tự build trên GitHub:** mỗi lần push, GitHub Actions sẽ:
1. Chạy self-test CLI và smoke test giao diện, cả với Flet giả lập lẫn Flet thật.
2. Chạy `flet build linux`.
3. Chụp màn hình từng trang của ứng dụng đã build, chạy ở chế độ mô phỏng trên màn hình ảo.
4. Tạo hai gói `.deb` và đặt trong Artifacts.

Khi push tag dạng `v*`, hai gói được đính kèm vào Release:
```bash
git tag v1.4.0 && git push origin v1.4.0
```

### Cấu trúc thư mục
```
tslinux.py              backend MSR, Controller dùng chung, CLI, daemon, giao diện Tk dự phòng
ui/main.py              giao diện Material 3 (Flet / Flutter)
ui/assets/icon.png      icon ứng dụng
tests/                  smoke test giao diện (+ Flet giả lập khi máy chưa cài Flet)
tslinux.service         systemd unit (daemon --boot)
install.sh              cài trực tiếp, không cần .deb
build-deb.sh            đóng gói .deb
Makefile                check / smoke / ui-sim / deb / app / deb-app / install / clean
packaging/              launcher, polkit policy, .desktop, control và script của gói Debian
.github/workflows/      CI build .deb
```

## Đối chiếu tính năng với ThrottleStop 9.7.3

### Cửa sổ chính
| ThrottleStop | TSLinux | Ghi chú |
|---|---|---|
| Clock Modulation | ✅ | Bước 12,5 % |
| Set Multiplier | ✅ | Khi Speed Shift bật, app giới hạn HWP max theo hệ số này, nên xung thật sự bị khóa |
| Speed Shift EPP | ✅ | Ghi qua sysfs của intel_pstate, nếu không được thì ghi MSR 0x774 |
| Power Saver | ✅ | Khi C0% thấp hơn ngưỡng thì hạ về hệ số thấp nhất, có khoảng trễ để tránh bật tắt liên tục |
| Disable Turbo, BD PROCHOT, SpeedStep, C1E | ✅ | |
| More Data, Log File, Stop Data | ✅ | Log dạng CSV, có cột GPU và pin |
| 4 Profile, Save, Turn On / Turn Off | ✅ | Turn Off khôi phục giá trị gốc |
| Bảng FID / C0% / Mod / °C / Max / VID | ✅ | Thêm C3/C6/C7, BCLK, công suất PKG/Cores/GPU/DRAM kèm Min/Max, RAM DDR, Up Time |
| Đèn PROCHOT / EDP OTHER / PL1 / PL2 | ✅ | Thêm đèn PWR SAVER và ALARM |
| Reset Max | ✅ | Reset nhiệt độ max, công suất min/max và VID min/max |
| Cửa sổ Voltage (riêng của TSLinux) | ➕ | VID hiện tại, Min, Max theo từng nhân và cả gói CPU. Offset, chế độ, Target của từng plane FIVR so với giá trị đặt trong profile. Điện áp pin. Biểu đồ VID và FID theo thời gian |

### FIVR
| ThrottleStop | TSLinux | Ghi chú |
|---|---|---|
| Offset Voltage cho Core, Cache, Intel GPU, System Agent, Analog I/O | ✅ | Ghi xong đọc lại để phát hiện bị khóa |
| Unlock Adjustable Voltage | ✅ | Cột "Unlock" theo từng plane |
| Adaptive / Static, Extra Turbo Voltage | ✅ | Static chỉ có tác dụng trên CPU đã mở khóa. Trên 8750H gần như chắc chắn bị từ chối |
| Turbo Ratio Limits | ✅ | |
| Cache Ratio (min/max) | ✅ | MSR 0x620 |
| Speed Shift Min/Max theo profile | ✅ | |
| Zero Offset, Reset Voltage | ✅ | |
| Safe Start (bật/tắt được) | ✅ | Nếu treo máy sau khi đổi undervolt, lần boot sau sẽ bỏ qua FIVR |

### TPL
| ThrottleStop | TSLinux | Ghi chú |
|---|---|---|
| Long Power PL1, Short Power PL2, Turbo Time Limit, Clamp, Lock | ✅ | MSR 0x610 |
| Sync MMIO, Lock MMIO | ✅ | MCHBAR qua `/dev/mem`. Có thể cần `iomem=relaxed` |
| PP0 Power Limit, PP0 Turbo Time Limit, PP0 Lock | ✅ | |
| PP0 Current Limit / Power Limit 4 | ✅ | MSR 0x601 |
| PROCHOT Offset (TCC) | ✅ | Có hiển thị trạng thái khóa |
| TDP Level (Config TDP) | ✅ | Nhiều máy 8750H chỉ có một mức |
| Power plan selector | ✅ | Trên Linux thay bằng CPU governor và power-profiles-daemon, chọn theo từng profile |

### Limits, C10, Options, TS Bench
| ThrottleStop | TSLinux | Ghi chú |
|---|---|---|
| Limit Reasons CORE/GPU/RING (đang xảy ra và log, có nút xóa) | ✅ | |
| C10: % package C-state, % core C-state | ✅ | |
| Package C State limit, Demotion / Undemotion | ✅ | Bị vô hiệu nếu BIOS khóa |
| CPU temperature alarm, GPU alarm, chuyển profile khi có alarm | ✅ | GPU NVIDIA đọc qua nvidia-smi và không đánh thức dGPU đang ngủ. AMD đọc qua hwmon, iGPU Intel đọc MHz qua sysfs |
| AC Profile, Battery Profile, Low Battery % / Profile | ✅ | |
| DC exit time | ✅ | Thay bằng tự Turn Off sau N giây dùng pin |
| Run Program Before Profile Change | ✅ | |
| Hot Keys | ✅ | Hotkey toàn hệ thống, đọc thẳng từ `/dev/input`, chạy được cả X11 lẫn Wayland. Mặc định tắt |
| Sync Profiles | ✅ | |
| Timer, Start Minimized, Minimize on Close, On Top, °F | ✅ | |
| Hiện nhiệt độ trên Task Bar | ✅ | Hiện trên tiêu đề cửa sổ |
| Màu giao diện | ✅ | Có giao diện tối |
| TS Bench và High Scores, Clear All High Scores | ✅ | Bài test băm đa luồng. Thời gian không so trực tiếp được với TS Bench gốc |
| Tự áp dụng lại sau sleep/resume | ✅ | Daemon áp lại định kỳ, GUI phát hiện resume để áp ngay |

### Không đưa vào, và lý do
| Tính năng | Lý do |
|---|---|
| Per Core, P-core/E-core, V/F Point Offset Tuner | Chỉ có trên Intel 10–14th Gen HX/K. 8750H không có |
| Thermal Velocity Boost, AVX Offset, Ring Down Bin, Power Balance | 8750H không hỗ trợ |
| Chipset Clock Mod, Force TDP/TDC, Non Turbo Ratio, Unlock Maximum FID/VID | Chỉ dành cho CPU thế hệ cũ (Core 2, Nehalem) |
| IccMax | Lệnh mailbox chưa có tài liệu. Ghi sai có thể gây hại phần cứng |
| Icon khay hệ thống (Notification Area) | App chạy bằng root nên không gắn được vào khay của phiên người dùng. Thay bằng hiện thông tin trên tiêu đề cửa sổ cộng hotkey hiện/ẩn |
| Windows VBS / Core isolation | Trên Linux, thứ tương đương là Secure Boot / kernel lockdown. App sẽ cảnh báo nếu gặp |

## Undervolt i7-8750H: đọc trước khi dùng

1. **Có thể bị khóa.** Sau lỗ hổng Plundervolt, nhiều BIOS và microcode khóa việc ghi offset. Nếu cột "Đang chạy" vẫn là 0 mV, hoặc có báo "đọc lại không khớp", thì cần tắt *Undervolt Protection* hoặc *Overclocking Lock* trong BIOS. Phần mềm không vượt qua được khóa này.
2. **Secure Boot / kernel lockdown** chặn ghi MSR.
3. Nên thêm `msr.allow_writes=on` vào tham số kernel.
4. Hạ từng bước 10–20 mV. Mức thường gặp là Core/Cache −100 đến −150 mV, iGPU khoảng −50 mV. Mỗi con chip khác nhau.
5. **Nếu máy bị treo:** Safe Start sẽ bỏ qua FIVR ở lần boot sau. Muốn tắt hẳn mọi thiết lập khi boot thì thêm `tslinux.noapply` vào kernel cmdline từ màn hình GRUB.

## Chỉnh xung nhịp
- **Khóa hoặc giảm xung:** *Set Multiplier* (xung = hệ số × 100 MHz).
- **Giới hạn turbo theo số nhân đang chạy:** *FIVR → Turbo Ratio Limits*.
- **Khoảng xung min–max và EPP:** *FIVR → Speed Shift Min/Max* rồi bật *Speed Shift - EPP*.
- **Tự hạ xung khi máy rảnh:** *Power Saver*.
- **Xung cache/ring:** *FIVR → Cache Ratio*.
- 8750H khóa hệ số, nên không ép xung được quá 4,1 GHz.

Gỡ cài đặt: `sudo apt remove tslinux`. Dùng `purge` để xóa luôn cấu hình.
