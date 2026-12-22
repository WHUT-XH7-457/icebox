#!/usr/bin/env bash
# TEC-11 香橙派 Zero3 自带 Wi-Fi (wlan0) 联网配置脚本（保留 end0 192.168.10.50 有线调试口不变）
# 用法:
#   sudo bash deploy/wifi_setup.sh connect "<WiFi名称>" "<WiFi密码>"
#   sudo bash deploy/wifi_setup.sh status

set -euo pipefail

ACTION="${1:-status}"

case "$ACTION" in
  status)
    echo "=== 主机名 ==="
    hostnamectl --static || hostname
    echo "=== 网络接口地址 ==="
    ip -4 -br addr
    ;;
  connect)
    SSID="${2:?请提供 Wi-Fi 名称 (SSID)}"
    PSK="${3:?请提供 Wi-Fi 密码}"
    hostnamectl set-hostname icebox || true
    cat > /etc/netplan/20-icebox-wifi.yaml << EOF
network:
  version: 2
  renderer: networkd
  wifis:
    wlan0:
      optional: true
      dhcp4: yes
      access-points:
        "${SSID}":
          password: "${PSK}"
EOF
    chmod 600 /etc/netplan/20-icebox-wifi.yaml
    netplan apply
    sleep 4
    echo "Wi-Fi 配置已应用，当前地址："
    ip -4 addr show wlan0 || true
    echo "手机同局域网可访问: http://<上方wlan0的IP>:8000"
    ;;
  *)
    echo "用法: $0 {status | connect <SSID> <PASSWORD>}"
    exit 1
    ;;
esac
