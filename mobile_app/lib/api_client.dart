import 'dart:async';
import 'dart:convert';
import 'dart:io';

class Tec11ApiClient {
  String hostPort;
  String token;

  WebSocket? _ws;
  Timer? _reconnectTimer;
  bool _disposed = false;

  final void Function(Map<String, dynamic> status) onStatus;
  final void Function(bool connected, String endpoint) onConnectionChanged;

  static const List<String> presetHosts = [
    '10.76.136.173:8000', // 香橙派 WHUT-ISP Wi-Fi 直连
    '127.0.0.1:8000',     // USB ADB 直连桥接
    '10.76.87.129:8000',  // PC 局域网 Wi-Fi 桥接
    '192.168.10.50:8000', // 香橙派有线 / 直连网段
    '10.42.0.1:8000',     // 香橙派 AP 热点模式
  ];

  Tec11ApiClient({
    required this.hostPort,
    required this.token,
    required this.onStatus,
    required this.onConnectionChanged,
  });

  String _cleanHost(String raw) {
    var s = raw.trim();
    if (s.startsWith('http://')) s = s.substring(7);
    if (s.startsWith('https://')) s = s.substring(8);
    if (s.endsWith('/')) s = s.substring(0, s.length - 1);
    if (!s.contains(':')) s = '$s:8000';
    return s;
  }

  Uri _httpUri(String path, [Map<String, String>? query]) {
    final hp = _cleanHost(hostPort);
    return Uri.http(hp, path, query);
  }

  String _wsUrl() {
    final hp = _cleanHost(hostPort);
    return 'ws://$hp/ws/live';
  }

  Future<bool> probeHost(String candidate, {Duration timeout = const Duration(milliseconds: 1200)}) async {
    final client = HttpClient()..connectionTimeout = timeout;
    try {
      final hp = _cleanHost(candidate);
      final req = await client.getUrl(Uri.http(hp, '/api/status')).timeout(timeout);
      final resp = await req.close().timeout(timeout);
      if (resp.statusCode == 200) {
        final body = await resp.transform(utf8.decoder).join().timeout(timeout);
        final decoded = jsonDecode(body);
        if (decoded is Map<String, dynamic> && decoded.containsKey('temps')) {
          return true;
        }
      }
    } catch (_) {
    } finally {
      client.close(force: true);
    }
    return false;
  }

  Future<String?> autoDiscoverAndConnect() async {
    final candidates = <String>{
      _cleanHost(hostPort),
      ...presetHosts,
    }.toList();

    for (final c in candidates) {
      if (_disposed) return null;
      final ok = await probeHost(c);
      if (ok) {
        hostPort = c;
        await fetchStatus();
        connectWebSocket();
        return c;
      }
    }
    connectWebSocket();
    return null;
  }

  void updateEndpoint(String newHostPort, String newToken) {
    hostPort = _cleanHost(newHostPort);
    token = newToken.trim();
    _reconnectTimer?.cancel();
    _closeWs();
    fetchStatus().catchError((_) => <String, dynamic>{});
    connectWebSocket();
  }

  void connectWebSocket() {
    if (_disposed) return;
    _reconnectTimer?.cancel();
    _closeWs();

    final target = _cleanHost(hostPort);
    WebSocket.connect(_wsUrl())
        .timeout(const Duration(seconds: 4))
        .then((ws) {
      if (_disposed) {
        ws.close();
        return;
      }
      _ws = ws;
      ws.pingInterval = const Duration(seconds: 5);
      onConnectionChanged(true, target);
      ws.listen(
        (dynamic data) {
          try {
            final map = jsonDecode(data.toString()) as Map<String, dynamic>;
            onStatus(map);
          } catch (_) {}
        },
        onDone: () => _scheduleReconnect(target),
        onError: (_) => _scheduleReconnect(target),
        cancelOnError: true,
      );
    }).catchError((_) {
      _scheduleReconnect(target);
    });
  }

  void _scheduleReconnect(String target) {
    if (_disposed) return;
    _closeWs();
    onConnectionChanged(false, target);
    _reconnectTimer?.cancel();
    _reconnectTimer = Timer(const Duration(seconds: 2), () async {
      if (_disposed) return;
      final ok = await probeHost(hostPort);
      if (!ok) {
        for (final p in presetHosts) {
          if (await probeHost(p, timeout: const Duration(milliseconds: 800))) {
            hostPort = p;
            break;
          }
        }
      }
      connectWebSocket();
    });
  }

  void _closeWs() {
    try {
      _ws?.close();
    } catch (_) {}
    _ws = null;
  }

  Future<Map<String, dynamic>> fetchStatus() async {
    final res = await _requestJson('GET', '/api/status');
    onStatus(res);
    return res;
  }

  Future<List<Map<String, dynamic>>> fetchHistory({double hours = 1.0, int step = 5}) async {
    final res = await _requestJson('GET', '/api/history', query: {
      'hours': hours.toString(),
      'step': step.toString(),
    });
    final pts = res['points'];
    if (pts is List) {
      return pts.whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList();
    }
    return [];
  }

  Future<List<Map<String, dynamic>>> fetchAlarms({int limit = 80}) async {
    final res = await _requestJson('GET', '/api/alarms', query: {
      'limit': limit.toString(),
    });
    final evs = res['events'];
    if (evs is List) {
      return evs.whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList();
    }
    return [];
  }

  Future<Map<String, dynamic>> setSetpoint(double setpointC) async {
    final res = await _requestJson('POST', '/api/setpoint', body: {'setpoint_c': setpointC});
    onStatus(res);
    return res;
  }

  Future<Map<String, dynamic>> setMode(String mode) async {
    final res = await _requestJson('POST', '/api/mode', body: {'mode': mode});
    onStatus(res);
    return res;
  }

  Future<Map<String, dynamic>> setController(String controllerType) async {
    final res = await _requestJson('POST', '/api/controller', body: {'controller_type': controllerType});
    onStatus(res);
    return res;
  }

  Future<Map<String, dynamic>> setSensorMapping(Map<String, String> mapping) async {
    final res = await _requestJson('POST', '/api/sensors/map', body: {'mapping': mapping});
    onStatus(res);
    return res;
  }

  Future<Map<String, dynamic>> startDefrost() async {
    final res = await _requestJson('POST', '/api/defrost', body: {});
    onStatus(res);
    return res;
  }

  Future<Map<String, dynamic>> _requestJson(
    String method,
    String path, {
    Map<String, String>? query,
    Map<String, dynamic>? body,
  }) async {
    final client = HttpClient()..connectionTimeout = const Duration(seconds: 4);
    try {
      final uri = _httpUri(path, query);
      final req = await client.openUrl(method, uri).timeout(const Duration(seconds: 4));
      req.headers.set('Accept', 'application/json');
      if (token.isNotEmpty) {
        req.headers.set('X-Access-Token', token);
      }
      if (body != null) {
        final bytes = utf8.encode(jsonEncode(body));
        req.headers.contentType = ContentType.json;
        req.contentLength = bytes.length;
        req.add(bytes);
      }
      final resp = await req.close().timeout(const Duration(seconds: 5));
      final text = await resp.transform(utf8.decoder).join();
      if (resp.statusCode < 200 || resp.statusCode >= 300) {
        String msg = 'HTTP ${resp.statusCode}';
        try {
          final err = jsonDecode(text);
          if (err is Map && err['detail'] != null) {
            msg = err['detail'].toString();
          }
        } catch (_) {}
        throw HttpException(msg);
      }
      final decoded = jsonDecode(text);
      if (decoded is Map<String, dynamic>) {
        return decoded;
      }
      return <String, dynamic>{};
    } finally {
      client.close(force: true);
    }
  }

  void dispose() {
    _disposed = true;
    _reconnectTimer?.cancel();
    _closeWs();
  }
}
