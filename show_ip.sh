#!/usr/bin/env bash
# Icon "Địa chỉ bãi xe" trên desktop của Pi: hiện địa chỉ mở dashboard từ máy khác + trạng thái app/Internet.
# Cài icon: bash show_ip.sh --install
PORT=8000

if [ "$1" = "--install" ]; then
    mkdir -p "$HOME/Desktop" "$HOME/.config/libfm"
    f="$HOME/Desktop/Địa chỉ bãi xe.desktop"  # desktop của Pi hiện tên file làm nhãn icon
    cat > "$f" <<EOF
[Desktop Entry]
Type=Application
Name=Địa chỉ bãi xe
Comment=Hiện địa chỉ mở dashboard bãi xe từ laptop / điện thoại
Exec=$(readlink -f "$0")
Icon=network-workgroup
Terminal=false
EOF
    chmod +x "$f" "$(readlink -f "$0")"
    gio set "$f" metadata::trusted true 2>/dev/null
    # bấm đúp là chạy luôn, không hỏi "Thực thi / Mở bằng trình soạn thảo"
    grep -q '^quick_exec' "$HOME/.config/libfm/libfm.conf" 2>/dev/null ||
        printf '[config]\nquick_exec=1\n' >> "$HOME/.config/libfm/libfm.conf"
    echo "Đã tạo icon: $f"
    exit 0
fi

lines=""
while read -r _ dev _ addr _; do
    ip=${addr%/*}
    case $dev in
        wl*) name="WiFi $(nmcli -t -f active,ssid dev wifi 2>/dev/null | sed -n 's/^yes://p' | head -1)" ;;
        eth* | en*) name="Dây mạng LAN" ;;
        *) name=$dev ;;
    esac
    lines+="   <b>http://$ip:$PORT</b>    ($name)\n"
done < <(ip -4 -o addr show scope global)
[ -z "$lines" ] && lines="   <b>Pi chưa vào mạng nào</b>: bật WiFi / cắm dây mạng\n"

curl -s -m 2 -o /dev/null "http://localhost:$PORT" && app="đang chạy" || app="CHƯA CHẠY (đợi 15 giây sau khi bật Pi)"
curl -s -m 3 -o /dev/null https://userapi.sepay.vn && net="có (tự nhận tiền qua SePay)" || net="KHÔNG (bảo vệ bấm \"Đã nhận\" bằng tay)"

zenity --question --title="Địa chỉ bãi xe" --width=460 --ok-label="Mở dashboard" --cancel-label="Đóng" \
    --text="Mở dashboard trên laptop / điện thoại cùng mạng:\n\n${lines}   <b>http://$(hostname).local:$PORT</b>    (tên dễ nhớ, có máy không hỗ trợ)\n\nApp bãi xe: $app\nInternet: $net" \
    && exec chromium "http://localhost:$PORT"
