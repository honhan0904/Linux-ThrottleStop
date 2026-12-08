# TSLinux 1.3: ThrottleStop cho Linux (tối ưu cho i7-8750H)

Công cụ chỉnh CPU Intel có giao diện đồ họa, làm theo ThrottleStop 9.7.3. Có undervolt (FIVR), power limit, BD PROCHOT, clock modulation, khóa xung, Speed Shift, Power Saver, theo dõi xung nhịp, nhiệt độ, điện áp, GPU và pin, alarm, hotkey, log và TS Bench. Chỉ cần Python 3 và Tkinter.

## Cài đặt

**Từ bản phát hành:** tải file `tslinux_<version>_all.deb` trong mục [Releases](../../releases) hoặc Actions, rồi chạy:
```bash
sudo apt install ./tslinux_1.3.0_all.deb
tslinux-gui                                  # hoặc mở "TSLinux" trong menu
```

**Không dùng .deb (Fedora, Arch, …):** `sudo ./install.sh` (cần python3 và tkinter). Gỡ bằng `sudo ./install.sh --uninstall`.

| Lệnh | Tác dụng |
|---|---|
| `sudo tslinux status` | In trạng thái CPU |
| `sudo tslinux apply --profile 2` | Áp dụng profile 2 một lần (`--no-fivr` để bỏ qua undervolt) |
| `sudo systemctl enable --now tslinux` | Chạy nền: áp dụng khi boot và áp lại định kỳ. Cần bật *Options → Áp dụng khi boot* |

Cấu hình lưu tại `/etc/tslinux/config.json`.

## Build từ mã nguồn

Không cần biên dịch, vì chương trình là một file Python. "Build" ở đây là đóng gói thành `.deb`.

```bash
git clone https://github.com/honhan0904/Linux-ThrottleStop.git
cd Linux-ThrottleStop
make check      # kiểm tra cú pháp và tự test với CPU giả lập, không đụng phần cứng
make run-sim    # mở giao diện với i7-8750H giả lập (cần python3-tk)
make deb        # tạo dist/tslinux_<version>_all.deb (chỉ cần dpkg-deb)
sudo apt install ./dist/tslinux_*_all.deb
```

Nếu không có `make`, chạy thẳng `./build-deb.sh`. Phiên bản được lấy từ dòng `VERSION = "..."` trong `tslinux.py`.

**Tự build trên GitHub:** mỗi lần push lên `main`, GitHub Actions sẽ chạy self-test, build file `.deb` và đặt nó trong phần Artifacts của lượt chạy. Khi push một tag dạng `v*`, file `.deb` sẽ được đính kèm vào Release:
```bash
git tag v1.3.0 && git push origin v1.3.0
```

### Cấu trúc thư mục
```
tslinux.py              toàn bộ chương trình (backend MSR, GUI Tkinter, CLI, daemon)
tslinux.service         systemd unit (daemon --boot)
install.sh              cài trực tiếp, không cần .deb
build-deb.sh            đóng gói .deb
Makefile                deb / check / run-sim / install / clean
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
