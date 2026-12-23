import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'api_client.dart';
import 'chart_painter.dart';

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  SystemChrome.setSystemUIOverlayStyle(
    const SystemUiOverlayStyle(
      statusBarColor: Colors.transparent,
      statusBarIconBrightness: Brightness.light,
    ),
  );
  runApp(const Tec11App());
}

class Tec11App extends StatelessWidget {
  const Tec11App({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'TEC-11 冷藏箱',
      debugShowCheckedModeBanner: false,
      themeMode: ThemeMode.dark,
      darkTheme: ThemeData(
        useMaterial3: true,
        brightness: Brightness.dark,
        scaffoldBackgroundColor: const Color(0xFF0B1120),
        colorScheme: const ColorScheme.dark(
          primary: Color(0xFF38BDF8),
          secondary: Color(0xFF22C55E),
          surface: Color(0xFF131C31),
          error: Color(0xFFEF4444),
        ),
        cardTheme: CardThemeData(
          color: const Color(0xFF131C31),
          elevation: 0,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(16),
            side: const BorderSide(color: Color(0xFF263554)),
          ),
        ),
      ),
      home: const HomeScreen(),
    );
  }
}

class HomeScreen extends StatefulWidget {
  const HomeScreen({super.key});

  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> {
  static const Map<String, String> stateLabels = {
    'off': '待机关闭 (PWM 0%)',
    'cooling': '制冷运行中',
    'holding': '恒温保持中',
    'door_open': '门已打开 · 暂停制冷',
    'door_resume_wait': '已关门 · 延时恢复中',
    'defrosting': '自动除霜中',
    'hot_derating': '热端偏高 · 自动降功率',
    'freeze_guard': '防冻保护暂停中',
    'fault_overheat': '热端过热切断保护！',
    'fault_sensor': '关键探头离线保护',
    'manual': '手动调试模式',
  };

  late final Tec11ApiClient _client;
  int _tabIndex = 0;
  bool _connected = false;
  String _activeEndpoint = '10.76.87.129:8000';

  Map<String, dynamic> _status = {};
  bool _sliderDragging = false;
  double _sliderSetpoint = 4.0;
  bool? _prevDoorOpen;

  // 曲线页
  String _chartRangeKey = '1,5';
  List<Map<String, dynamic>> _chartPoints = [];
  bool _loadingChart = false;
  int? _chartSelectedIdx;

  // 探头映射草稿
  final Map<String, String> _draftMapping = {};
  bool _mappingSynced = false;

  // 设置与告警页
  late final TextEditingController _hostCtrl;
  late final TextEditingController _tokenCtrl;
  List<Map<String, dynamic>> _events = [];
  bool _discovering = false;

  @override
  void initState() {
    super.initState();
    _hostCtrl = TextEditingController(text: _activeEndpoint);
    _tokenCtrl = TextEditingController(text: 'icebox2026');

    _client = Tec11ApiClient(
      hostPort: _activeEndpoint,
      token: 'icebox2026',
      onStatus: _handleStatusUpdate,
      onConnectionChanged: (ok, ep) {
        if (!mounted) return;
        setState(() {
          _connected = ok;
          _activeEndpoint = ep;
          if (_hostCtrl.text.trim().isEmpty || ok) {
            _hostCtrl.text = ep;
          }
        });
      },
    );

    _runAutoDiscover();
  }

  Future<void> _runAutoDiscover() async {
    if (!mounted) return;
    setState(() => _discovering = true);
    final found = await _client.autoDiscoverAndConnect();
    if (!mounted) return;
    setState(() {
      _discovering = false;
      if (found != null) {
        _activeEndpoint = found;
        _hostCtrl.text = found;
      }
    });
  }

  void _handleStatusUpdate(Map<String, dynamic> s) {
    if (!mounted || s.isEmpty) return;
    final door = s['door'] as Map<String, dynamic>?;
    final isOpen = door?['open'] == true;

    if (_prevDoorOpen != null && _prevDoorOpen != isOpen) {
      HapticFeedback.mediumImpact();
    }
    _prevDoorOpen = isOpen;

    setState(() {
      _status = s;
      if (!_sliderDragging && s['setpoint_c'] is num) {
        _sliderSetpoint = (s['setpoint_c'] as num).toDouble();
      }
      if (!_mappingSynced && s['sensor_mapping'] is Map) {
        final m = Map<String, dynamic>.from(s['sensor_mapping'] as Map);
        for (final k in const ['t_box', 't_cold', 't_hot', 't_env']) {
          if (m[k] != null) _draftMapping[k] = m[k].toString();
        }
        if (_draftMapping.isNotEmpty) _mappingSynced = true;
      }
    });
  }

  @override
  void dispose() {
    _client.dispose();
    _hostCtrl.dispose();
    _tokenCtrl.dispose();
    super.dispose();
  }

  void _snack(String msg, {bool isError = false}) {
    if (!mounted) return;
    ScaffoldMessenger.of(context)
      ..hideCurrentSnackBar()
      ..showSnackBar(
        SnackBar(
          content: Text(msg),
          backgroundColor: isError ? const Color(0xFFB91C1C) : const Color(0xFF1E293B),
          duration: const Duration(seconds: 2),
          behavior: SnackBarBehavior.floating,
        ),
      );
  }

  Future<void> _changeSetpoint(double target) async {
    final val = ((target.clamp(-1.0, 8.0)) * 2).round() / 2.0;
    final curSp = (_status['setpoint_c'] as num?)?.toDouble() ?? 4.0;

    if (val < 1.0 && curSp >= 1.0) {
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (ctx) => AlertDialog(
          backgroundColor: const Color(0xFF131C31),
          title: const Text('低温结冰与结霜确认'),
          content: Text(
            '目标温度 ${val.toStringAsFixed(1)} ℃ 低于 1 ℃，箱内液体饮品可能结冰，冷端散热片会结霜（系统已开启自动周期除霜）。确定设定吗？',
          ),
          actions: [
            TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('取消')),
            FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('确认设定')),
          ],
        ),
      );
      if (confirmed != true) {
        setState(() => _sliderSetpoint = curSp);
        return;
      }
    }

    setState(() => _sliderSetpoint = val);
    try {
      await _client.setSetpoint(val);
      HapticFeedback.selectionClick();
      _snack('目标温度已设为 ${val.toStringAsFixed(1)} ℃');
    } catch (e) {
      _snack('设定失败: $e', isError: true);
    }
  }

  Future<void> _loadChart() async {
    setState(() => _loadingChart = true);
    try {
      final parts = _chartRangeKey.split(',');
      final pts = await _client.fetchHistory(
        hours: double.parse(parts[0]),
        step: int.parse(parts[1]),
      );
      if (mounted) {
        setState(() {
          _chartPoints = pts;
          if (_chartSelectedIdx != null && _chartSelectedIdx! >= pts.length) {
            _chartSelectedIdx = null;
          }
        });
      }
    } catch (e) {
      _snack('加载曲线失败: $e', isError: true);
    } finally {
      if (mounted) setState(() => _loadingChart = false);
    }
  }

  Future<void> _loadEvents() async {
    try {
      final evs = await _client.fetchAlarms(limit: 80);
      if (mounted) setState(() => _events = evs);
    } catch (e) {
      _snack('读取告警失败: $e', isError: true);
    }
  }

  String _fmtTemp(dynamic v, {int digits = 2}) {
    if (v is num) return v.toDouble().toStringAsFixed(digits);
    return '--.-';
  }

  @override
  Widget build(BuildContext context) {
    final alarms = (_status['alarms'] is List)
        ? (_status['alarms'] as List).map((e) => e.toString()).toList()
        : const <String>[];

    return Scaffold(
      appBar: AppBar(
        backgroundColor: const Color(0xFF0B1120),
        surfaceTintColor: Colors.transparent,
        title: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('TEC-11 智能恒温冷藏箱', style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
            Text(
              _discovering ? '正在自动搜索香橙派...' : '通道: $_activeEndpoint',
              style: const TextStyle(fontSize: 11, color: Color(0xFF94A3B8)),
            ),
          ],
        ),
        actions: [
          Padding(
            padding: const EdgeInsets.only(right: 14),
            child: InkWell(
              borderRadius: BorderRadius.circular(20),
              onTap: () => setState(() => _tabIndex = 3),
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                decoration: BoxDecoration(
                  color: const Color(0xFF1B2742),
                  borderRadius: BorderRadius.circular(999),
                  border: Border.all(
                    color: _connected ? const Color(0xFF22C55E) : const Color(0xFFF59E0B),
                  ),
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Container(
                      width: 8,
                      height: 8,
                      decoration: BoxDecoration(
                        shape: BoxShape.circle,
                        color: _connected ? const Color(0xFF22C55E) : const Color(0xFFF59E0B),
                      ),
                    ),
                    const SizedBox(width: 6),
                    Text(
                      _connected ? '实时在线' : '重连中',
                      style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ],
      ),
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.fromLTRB(14, 6, 14, 24),
          children: [
            if (alarms.isNotEmpty)
              Container(
                margin: const EdgeInsets.only(bottom: 12),
                padding: const EdgeInsets.all(12),
                decoration: BoxDecoration(
                  color: const Color(0x2AEF4444),
                  borderRadius: BorderRadius.circular(12),
                  border: Border.all(color: const Color(0x88EF4444)),
                ),
                child: Text(
                  alarms.map((a) => '⚠ $a').join('\n'),
                  style: const TextStyle(color: Color(0xFFFECACA), fontSize: 13),
                ),
              ),
            if (_tabIndex == 0) _buildControlTab(),
            if (_tabIndex == 1) _buildChartTab(),
            if (_tabIndex == 2) _buildSensorsTab(),
            if (_tabIndex == 3) _buildSettingsTab(),
          ],
        ),
      ),
      bottomNavigationBar: NavigationBar(
        backgroundColor: const Color(0xFF131C31),
        indicatorColor: const Color(0x3338BDF8),
        selectedIndex: _tabIndex,
        onDestinationSelected: (idx) {
          setState(() => _tabIndex = idx);
          if (idx == 1) _loadChart();
          if (idx == 3) _loadEvents();
        },
        destinations: const [
          NavigationDestination(icon: Icon(Icons.ac_unit_rounded), label: '控温首页'),
          NavigationDestination(icon: Icon(Icons.show_chart_rounded), label: '温度曲线'),
          NavigationDestination(icon: Icon(Icons.sensors_rounded), label: '探头标定'),
          NavigationDestination(icon: Icon(Icons.wifi_tethering_rounded), label: '连接与告警'),
        ],
      ),
    );
  }

  Widget _buildDoorBanner() {
    final door = (_status['door'] as Map<String, dynamic>?) ?? const {};
    final isOpen = door['open'] == true;
    final openSec = ((door['open_sec'] as num?) ?? 0.0).toDouble();
    final mode = _status['mode']?.toString() ?? 'off';

    final borderColor = isOpen ? const Color(0xFFF59E0B) : const Color(0x8822C55E);
    final bgColor = isOpen ? const Color(0x22F59E0B) : const Color(0xFF131C31);
    final lampColor = isOpen ? const Color(0xFFF59E0B) : const Color(0xFF22C55E);

    return AnimatedContainer(
      duration: const Duration(milliseconds: 220),
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.symmetric(horizontal: 15, vertical: 13),
      decoration: BoxDecoration(
        color: bgColor,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: borderColor, width: 1.5),
      ),
      child: Row(
        children: [
          Container(
            width: 14,
            height: 14,
            decoration: BoxDecoration(
              shape: BoxShape.circle,
              color: lampColor,
              boxShadow: [BoxShadow(color: lampColor.withValues(alpha: 0.7), blurRadius: 10)],
            ),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  isOpen ? '箱门已打开（门磁分开）' : '箱门已关闭（门磁吸合）',
                  style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 2),
                Text(
                  isOpen
                      ? '已持续开启 ${openSec.toStringAsFixed(1)} 秒 · ${mode == "off" ? "当前待机中" : "已联动切断 TEC 制冷"}'
                      : 'MC-38 在线 · Pin 11 (PC6) 闭合导通',
                  style: const TextStyle(fontSize: 12, color: Color(0xFF94A3B8)),
                ),
              ],
            ),
          ),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
            decoration: BoxDecoration(
              color: isOpen ? const Color(0x38F59E0B) : const Color(0x2822C55E),
              borderRadius: BorderRadius.circular(999),
            ),
            child: Text(
              isOpen ? 'HIGH · 断开' : 'LOW · 闭合',
              style: TextStyle(
                fontSize: 12,
                fontWeight: FontWeight.w700,
                color: isOpen ? const Color(0xFFFDE68A) : const Color(0xFF86EFAC),
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildControlTab() {
    final temps = (_status['temps'] as Map<String, dynamic>?) ?? const {};
    final act = (_status['actuators'] as Map<String, dynamic>?) ?? const {};
    final stateCode = _status['state']?.toString() ?? 'off';
    final mode = _status['mode']?.toString() ?? 'off';
    final ctrlType = _status['controller_type']?.toString() ?? 'learned';
    final ctrlUsed = _status['controller_used']?.toString() ?? '--';
    final mlLoaded = _status['ml_model_loaded'] == true;
    final tecDuty = ((act['tec_duty'] as num?) ?? 0.0).toDouble().clamp(0.0, 1.0);
    final fanDuty = ((act['fan_duty'] as num?) ?? 0.0).toDouble().clamp(0.0, 1.0);
    final estPower = ((act['est_power_w'] as num?) ?? 0.0).toDouble();
    final effSp = ((_status['effective_setpoint_c'] as num?) ?? _sliderSetpoint).toDouble();

    return Column(
      children: [
        _buildDoorBanner(),
        Card(
          child: Padding(
            padding: const EdgeInsets.symmetric(vertical: 18, horizontal: 16),
            child: Column(
              children: [
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
                  decoration: BoxDecoration(
                    color: const Color(0xFF1B2742),
                    borderRadius: BorderRadius.circular(999),
                  ),
                  child: Text(
                    stateLabels[stateCode] ?? stateCode,
                    style: const TextStyle(color: Color(0xFF38BDF8), fontSize: 12, fontWeight: FontWeight.w700),
                  ),
                ),
                const SizedBox(height: 10),
                Row(
                  mainAxisAlignment: MainAxisAlignment.center,
                  crossAxisAlignment: CrossAxisAlignment.baseline,
                  textBaseline: TextBaseline.alphabetic,
                  children: [
                    Text(
                      _fmtTemp(temps['t_box'], digits: 1),
                      style: const TextStyle(fontSize: 58, fontWeight: FontWeight.w800, height: 1.05),
                    ),
                    const SizedBox(width: 4),
                    const Text('℃', style: TextStyle(fontSize: 22, color: Color(0xFF94A3B8), fontWeight: FontWeight.w600)),
                  ],
                ),
                const SizedBox(height: 10),
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceEvenly,
                  children: [
                    _miniMeta('设定目标', '${_sliderSetpoint.toStringAsFixed(1)} ℃'),
                    _miniMeta('热端水冷', '${_fmtTemp(temps['t_hot'], digits: 1)} ℃'),
                    _miniMeta('估算功率', '${estPower.toStringAsFixed(1)} W'),
                  ],
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 10),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    const Text('目标温度控制 (−1.0 ~ 8.0 ℃)', style: TextStyle(fontSize: 13, color: Color(0xFF94A3B8), fontWeight: FontWeight.w600)),
                    Text('当前生效 ${effSp.toStringAsFixed(1)} ℃', style: const TextStyle(fontSize: 12, color: Color(0xFF38BDF8))),
                  ],
                ),
                const SizedBox(height: 10),
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    _stepBtn(Icons.remove_rounded, () => _changeSetpoint(_sliderSetpoint - 0.5)),
                    Text(
                      '${_sliderSetpoint.toStringAsFixed(1)} ℃',
                      style: const TextStyle(fontSize: 28, fontWeight: FontWeight.w800, color: Color(0xFF38BDF8)),
                    ),
                    _stepBtn(Icons.add_rounded, () => _changeSetpoint(_sliderSetpoint + 0.5)),
                  ],
                ),
                Slider(
                  value: _sliderSetpoint.clamp(-1.0, 8.0),
                  min: -1.0,
                  max: 8.0,
                  divisions: 18,
                  activeColor: const Color(0xFF38BDF8),
                  label: '${_sliderSetpoint.toStringAsFixed(1)} ℃',
                  onChangeStart: (_) => setState(() => _sliderDragging = true),
                  onChanged: (v) => setState(() => _sliderSetpoint = (v * 2).round() / 2.0),
                  onChangeEnd: (v) {
                    setState(() => _sliderDragging = false);
                    _changeSetpoint(v);
                  },
                ),
                const Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Text('-1℃ 极冷', style: TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
                    Text('2℃ 冷藏', style: TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
                    Text('5℃', style: TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
                    Text('8℃ 保鲜', style: TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
                  ],
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 10),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Text('运行模式', style: TextStyle(fontSize: 13, color: Color(0xFF94A3B8), fontWeight: FontWeight.w600)),
                    Text('开启前确认 12V 水泵循环', style: TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
                  ],
                ),
                const SizedBox(height: 10),
                Row(
                  children: [
                    _segOption('待机关闭', mode == 'off', danger: true, onTap: () => _switchMode('off', '待机关闭')),
                    const SizedBox(width: 8),
                    _segOption('自动恒温', mode == 'auto', onTap: () => _switchMode('auto', '自动恒温')),
                    const SizedBox(width: 8),
                    _segOption('夜间节能', mode == 'eco', onTap: () => _switchMode('eco', '夜间节能')),
                  ],
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 10),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    const Text('温控算法策略', style: TextStyle(fontSize: 13, color: Color(0xFF94A3B8), fontWeight: FontWeight.w600)),
                    Text(
                      '生效: $ctrlUsed${mlLoaded ? " (ML就绪)" : ""}',
                      style: const TextStyle(fontSize: 11, color: Color(0xFF38BDF8)),
                    ),
                  ],
                ),
                const SizedBox(height: 10),
                Row(
                  children: [
                    _segOption('学习型前馈', ctrlType == 'learned', onTap: () => _switchCtrl('learned', '学习型前馈')),
                    const SizedBox(width: 8),
                    _segOption('自适应 PI', ctrlType == 'adaptive_pi', onTap: () => _switchCtrl('adaptive_pi', '自适应 PI')),
                    const SizedBox(width: 8),
                    _segOption('固定 PI 基线', ctrlType == 'pi', onTap: () => _switchCtrl('pi', '固定 PI 基线')),
                  ],
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 10),
        Row(
          children: [
            Expanded(child: _dutyCard('TEC 制冷占空比', tecDuty, '')),
            const SizedBox(width: 10),
            Expanded(
              child: _dutyCard(
                '双风扇占空比',
                fanDuty,
                act['fan_kickstarting'] == true
                    ? ' (启动满速)'
                    : (act['fan_cooling_down'] == true ? ' (排余热)' : ''),
              ),
            ),
          ],
        ),
      ],
    );
  }

  Future<void> _switchMode(String m, String label) async {
    try {
      await _client.setMode(m);
      HapticFeedback.lightImpact();
      _snack('已切换至 $label');
    } catch (e) {
      _snack('模式切换失败: $e', isError: true);
    }
  }

  Future<void> _switchCtrl(String c, String label) async {
    try {
      await _client.setController(c);
      HapticFeedback.selectionClick();
      _snack('温控算法已切换为 $label');
    } catch (e) {
      _snack('算法切换失败: $e', isError: true);
    }
  }

  Widget _buildChartTab() {
    final theory = (_status['theory'] as Map<String, dynamic>?) ?? const {};
    final t1Min = theory['t1_min_c'];
    final etaMin = theory['eta_min'];
    final tauMin = theory['tau_min'];
    final netW = theory['net_cooling_w'];
    final mode = _status['mode']?.toString() ?? 'off';

    String etaText = '-- 分钟';
    if (etaMin is num) {
      etaText = etaMin.toDouble() <= 0.1 ? '已达热平衡' : '约 ${etaMin.toDouble().toStringAsFixed(0)} 分钟';
    }

    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                const Text('历史温度与热平衡极限曲线', style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700)),
                IconButton(
                  onPressed: _loadChart,
                  icon: _loadingChart
                      ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
                      : const Icon(Icons.refresh_rounded, size: 20),
                ),
              ],
            ),
            const SizedBox(height: 6),
            Row(
              children: [
                Expanded(
                  child: Container(
                    padding: const EdgeInsets.all(11),
                    decoration: BoxDecoration(
                      color: const Color(0xFF1B2742),
                      borderRadius: BorderRadius.circular(12),
                      border: Border.all(color: const Color(0x592DD4BF)),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const Text('T1 理论最低温 (依据T3)', style: TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
                        const SizedBox(height: 4),
                        Text(
                          '${_fmtTemp(t1Min)} ℃',
                          style: const TextStyle(fontSize: 19, fontWeight: FontWeight.w800, color: Color(0xFF2DD4BF)),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          netW is num ? '净制冷驱动 ${netW.toDouble().toStringAsFixed(1)} W' : '净制冷驱动 -- W',
                          style: const TextStyle(fontSize: 10.5, color: Color(0xFF94A3B8)),
                        ),
                      ],
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: Container(
                    padding: const EdgeInsets.all(11),
                    decoration: BoxDecoration(
                      color: const Color(0xFF1B2742),
                      borderRadius: BorderRadius.circular(12),
                      border: Border.all(color: const Color(0x5938BDF8)),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const Text('预计达热平衡时间', style: TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
                        const SizedBox(height: 4),
                        Text(
                          etaText,
                          style: const TextStyle(fontSize: 19, fontWeight: FontWeight.w800, color: Color(0xFF38BDF8)),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          tauMin is num
                              ? 'τ ≈ ${tauMin.toDouble().toStringAsFixed(1)}m${mode == "off" ? " (按满载估)" : ""}'
                              : 'τ ≈ -- min',
                          style: const TextStyle(fontSize: 10.5, color: Color(0xFF94A3B8)),
                        ),
                      ],
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 10),
            Row(
              children: [
                _segOption('15分钟', _chartRangeKey == '0.25,2', onTap: () {
                  setState(() => _chartRangeKey = '0.25,2');
                  _loadChart();
                }),
                const SizedBox(width: 6),
                _segOption('1小时', _chartRangeKey == '1,5', onTap: () {
                  setState(() => _chartRangeKey = '1,5');
                  _loadChart();
                }),
                const SizedBox(width: 6),
                _segOption('6小时', _chartRangeKey == '6,30', onTap: () {
                  setState(() => _chartRangeKey = '6,30');
                  _loadChart();
                }),
                const SizedBox(width: 6),
                _segOption('24小时', _chartRangeKey == '24,120', onTap: () {
                  setState(() => _chartRangeKey = '24,120');
                  _loadChart();
                }),
              ],
            ),
            const SizedBox(height: 10),
            Container(
              width: double.infinity,
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
              decoration: BoxDecoration(
                color: const Color(0xFF1B2742),
                borderRadius: BorderRadius.circular(10),
                border: Border.all(color: const Color(0xFF263554)),
              ),
              child: _chartSelectedIdx != null && _chartSelectedIdx! < _chartPoints.length
                  ? Builder(builder: (_) {
                      final pt = _chartPoints[_chartSelectedIdx!];
                      final ts = ((pt['ts'] as num?) ?? 0).toDouble();
                      final pwm = (((pt['tec_duty'] as num?) ?? 0.0).toDouble() * 100).round();
                      final eta = pt['eta_min'];
                      final etaStr = eta is num ? '(${eta.round()}m)' : '';
                      return Row(
                        children: [
                          Expanded(
                            child: Text(
                              '${TempHistoryChartPainter.fmtHMS(ts)}  '
                              'T1:${_fmtTemp(pt['t_box'], digits: 1)}℃  '
                              '理论最低:${_fmtTemp(pt['t1_theory_min'], digits: 1)}℃$etaStr  '
                              'T2:${_fmtTemp(pt['t_cold'], digits: 1)}℃  '
                              'T3:${_fmtTemp(pt['t_hot'], digits: 1)}℃  '
                              'T4:${_fmtTemp(pt['t_env'], digits: 1)}℃  '
                              'PWM:$pwm%',
                              style: const TextStyle(fontSize: 11.2, color: Color(0xFFF1F5F9), height: 1.4),
                            ),
                          ),
                          InkWell(
                            onTap: () => setState(() => _chartSelectedIdx = null),
                            child: const Padding(
                              padding: EdgeInsets.only(left: 6),
                              child: Icon(Icons.close_rounded, size: 16, color: Color(0xFF94A3B8)),
                            ),
                          ),
                        ],
                      );
                    })
                  : const Text(
                      '手指点击或在曲线上左右滑动，查看该时刻各探头交点温度',
                      style: TextStyle(fontSize: 12, color: Color(0xFF94A3B8)),
                    ),
            ),
            const SizedBox(height: 10),
            SizedBox(
              height: 270,
              width: double.infinity,
              child: LayoutBuilder(
                builder: (context, constraints) {
                  void pickAt(double dx) {
                    final idx = TempHistoryChartPainter.findNearestIndex(
                      _chartPoints,
                      dx,
                      constraints.maxWidth,
                    );
                    if (idx != _chartSelectedIdx) {
                      setState(() => _chartSelectedIdx = idx);
                    }
                  }

                  return GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    onTapDown: (d) => pickAt(d.localPosition.dx),
                    onHorizontalDragStart: (d) => pickAt(d.localPosition.dx),
                    onHorizontalDragUpdate: (d) => pickAt(d.localPosition.dx),
                    child: CustomPaint(
                      painter: TempHistoryChartPainter(
                        _chartPoints,
                        selectedIndex: _chartSelectedIdx,
                      ),
                    ),
                  );
                },
              ),
            ),
            const SizedBox(height: 12),
            const Wrap(
              spacing: 14,
              runSpacing: 6,
              children: [
                _LegendDot(color: Color(0xFF38BDF8), label: 'T1 箱内'),
                _LegendDot(color: Color(0xFF2DD4BF), label: 'T1 理论最低(热平衡)'),
                _LegendDot(color: Color(0xFFA78BFA), label: 'T2 冷端'),
                _LegendDot(color: Color(0xFFEF4444), label: 'T3 热端'),
                _LegendDot(color: Color(0xFF22C55E), label: 'T4 环境'),
                _LegendDot(color: Color(0xFFF59E0B), label: '设定目标'),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildSensorsTab() {
    final temps = (_status['temps'] as Map<String, dynamic>?) ?? const {};
    final act = (_status['actuators'] as Map<String, dynamic>?) ?? const {};
    final disc = (_status['discovered_sensors'] as Map<String, dynamic>?) ?? const {};
    final ids = disc.keys.toList();
    final ffPct = (((act['feedforward_duty'] as num?) ?? 0.0) * 100).round();
    final piPct = (((act['pi_baseline_duty'] as num?) ?? 0.0) * 100).round();

    return Column(
      children: [
        _buildDoorBanner(),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    const Text('四路测温与算法分量', style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700)),
                    OutlinedButton.icon(
                      onPressed: () async {
                        try {
                          await _client.startDefrost();
                          _snack('已手动触发除霜');
                        } catch (e) {
                          _snack('触发失败: $e', isError: true);
                        }
                      },
                      icon: const Icon(Icons.air_rounded, size: 16),
                      label: const Text('手动除霜', style: TextStyle(fontSize: 12)),
                    ),
                  ],
                ),
                const SizedBox(height: 10),
                GridView.count(
                  crossAxisCount: 2,
                  shrinkWrap: true,
                  physics: const NeverScrollableScrollPhysics(),
                  mainAxisSpacing: 8,
                  crossAxisSpacing: 8,
                  childAspectRatio: 2.1,
                  children: [
                    _metricTile('T1 箱内空气', '${_fmtTemp(temps['t_box'])} ℃'),
                    _metricTile('T2 冷端散热片', '${_fmtTemp(temps['t_cold'])} ℃'),
                    _metricTile('T3 热端水冷头', '${_fmtTemp(temps['t_hot'])} ℃'),
                    _metricTile('T4 箱外环境', '${_fmtTemp(temps['t_env'])} ℃'),
                    _metricTile('学习前馈分量', '$ffPct%'),
                    _metricTile('纯 PI 基线对照', '$piPct%'),
                  ],
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 10),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text('DS18B20 探头位置在线绑定', style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700)),
                const SizedBox(height: 4),
                const Text(
                  '用手捏住某根探头观察下方实时温度升温，即可认出并绑定点位：',
                  style: TextStyle(fontSize: 12, color: Color(0xFF94A3B8)),
                ),
                const SizedBox(height: 10),
                Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  children: ids.map((id) {
                    final info = disc[id] as Map<String, dynamic>? ?? const {};
                    return Chip(
                      backgroundColor: const Color(0xFF1B2742),
                      label: Text(
                        '$id: ${_fmtTemp(info['temp_c'])}℃',
                        style: const TextStyle(fontSize: 12, color: Color(0xFF38BDF8)),
                      ),
                    );
                  }).toList(),
                ),
                const SizedBox(height: 10),
                _mappingRow('T1 箱内空气', 't_box', ids),
                _mappingRow('T2 冷端散热片', 't_cold', ids),
                _mappingRow('T3 热端水冷头', 't_hot', ids),
                _mappingRow('T4 箱外环境', 't_env', ids),
                const SizedBox(height: 12),
                Align(
                  alignment: Alignment.centerRight,
                  child: FilledButton.icon(
                    onPressed: () async {
                      try {
                        await _client.setSensorMapping(_draftMapping);
                        _snack('探头位置绑定已保存');
                      } catch (e) {
                        _snack('保存失败: $e', isError: true);
                      }
                    },
                    icon: const Icon(Icons.save_rounded, size: 18),
                    label: const Text('保存探头绑定'),
                  ),
                ),
              ],
            ),
          ),
        ),
      ],
    );
  }

  Widget _mappingRow(String label, String key, List<String> discoveredIds) {
    final cur = _draftMapping[key] ?? '';
    final options = <String>{...discoveredIds, if (cur.isNotEmpty) cur}.toList();
    if (options.isEmpty) return const SizedBox.shrink();
    final selected = options.contains(cur) ? cur : options.first;
    _draftMapping[key] = selected;

    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Text(label, style: const TextStyle(fontSize: 13)),
          DropdownButton<String>(
            value: selected,
            dropdownColor: const Color(0xFF1B2742),
            items: options
                .map((id) => DropdownMenuItem(value: id, child: Text(id, style: const TextStyle(fontSize: 12))))
                .toList(),
            onChanged: (v) {
              if (v != null) setState(() => _draftMapping[key] = v);
            },
          ),
        ],
      ),
    );
  }

  Widget _buildSettingsTab() {
    return Column(
      children: [
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text('主控连接配置', style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700)),
                const SizedBox(height: 10),
                TextField(
                  controller: _hostCtrl,
                  decoration: const InputDecoration(
                    labelText: '服务器地址 (IP:端口)',
                    hintText: '例如 10.76.87.129:8000 或 192.168.10.50:8000',
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                ),
                const SizedBox(height: 10),
                Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  children: [
                    ActionChip(
                      label: const Text('USB通道 127.0.0.1', style: TextStyle(fontSize: 11)),
                      onPressed: () => setState(() => _hostCtrl.text = '127.0.0.1:8000'),
                    ),
                    ActionChip(
                      label: const Text('电脑桥接 10.76.87.129', style: TextStyle(fontSize: 11)),
                      onPressed: () => setState(() => _hostCtrl.text = '10.76.87.129:8000'),
                    ),
                    ActionChip(
                      label: const Text('香橙派 192.168.10.50', style: TextStyle(fontSize: 11)),
                      onPressed: () => setState(() => _hostCtrl.text = '192.168.10.50:8000'),
                    ),
                    ActionChip(
                      label: const Text('热点 10.42.0.1', style: TextStyle(fontSize: 11)),
                      onPressed: () => setState(() => _hostCtrl.text = '10.42.0.1:8000'),
                    ),
                  ],
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: _tokenCtrl,
                  obscureText: true,
                  decoration: const InputDecoration(
                    labelText: '控制访问口令',
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                ),
                const SizedBox(height: 12),
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: _discovering ? null : _runAutoDiscover,
                        icon: const Icon(Icons.radar_rounded, size: 18),
                        label: const Text('自动搜索连接'),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: FilledButton.icon(
                        onPressed: () {
                          _client.updateEndpoint(_hostCtrl.text, _tokenCtrl.text);
                          _snack('已应用新连接地址与口令');
                        },
                        icon: const Icon(Icons.check_rounded, size: 18),
                        label: const Text('保存并重连'),
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 10),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    const Text('事件与告警记录', style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700)),
                    IconButton(onPressed: _loadEvents, icon: const Icon(Icons.refresh_rounded, size: 20)),
                  ],
                ),
                if (_events.isEmpty)
                  const Padding(
                    padding: EdgeInsets.symmetric(vertical: 16),
                    child: Text('暂无事件记录', style: TextStyle(color: Color(0xFF94A3B8), fontSize: 13)),
                  ),
                ..._events.take(40).map((e) {
                  final lvl = e['level']?.toString() ?? 'INFO';
                  final ts = ((e['ts'] as num?) ?? 0).toDouble();
                  final dt = DateTime.fromMillisecondsSinceEpoch((ts * 1000).round());
                  final timeStr =
                      '${dt.month.toString().padLeft(2, '0')}-${dt.day.toString().padLeft(2, '0')} ${dt.hour.toString().padLeft(2, '0')}:${dt.minute.toString().padLeft(2, '0')}:${dt.second.toString().padLeft(2, '0')}';
                  Color c = const Color(0xFF38BDF8);
                  if (lvl == 'WARN') c = const Color(0xFFF59E0B);
                  if (lvl == 'ERROR') c = const Color(0xFFEF4444);
                  return Container(
                    padding: const EdgeInsets.symmetric(vertical: 8),
                    decoration: const BoxDecoration(
                      border: Border(bottom: BorderSide(color: Color(0xFF263554), width: 0.6)),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text('[$lvl] ${e['message']}', style: TextStyle(fontSize: 13, color: c, fontWeight: FontWeight.w600)),
                        const SizedBox(height: 2),
                        Text('$timeStr · ${e['type']}', style: const TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
                      ],
                    ),
                  );
                }),
              ],
            ),
          ),
        ),
      ],
    );
  }

  Widget _miniMeta(String label, String val) {
    return Column(
      children: [
        Text(label, style: const TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
        const SizedBox(height: 2),
        Text(val, style: const TextStyle(fontSize: 14, fontWeight: FontWeight.w700)),
      ],
    );
  }

  Widget _stepBtn(IconData icon, VoidCallback onTap) {
    return InkWell(
      borderRadius: BorderRadius.circular(14),
      onTap: onTap,
      child: Container(
        width: 48,
        height: 48,
        decoration: BoxDecoration(
          color: const Color(0xFF1B2742),
          borderRadius: BorderRadius.circular(14),
          border: Border.all(color: const Color(0xFF263554)),
        ),
        child: Icon(icon, size: 24),
      ),
    );
  }

  Widget _segOption(String text, bool active, {bool danger = false, required VoidCallback onTap}) {
    final activeBorder = danger ? const Color(0xFFEF4444) : const Color(0xFF38BDF8);
    final activeBg = danger ? const Color(0x2EEF4444) : const Color(0x2E38BDF8);
    return Expanded(
      child: InkWell(
        borderRadius: BorderRadius.circular(12),
        onTap: onTap,
        child: Container(
          padding: const EdgeInsets.symmetric(vertical: 11, horizontal: 4),
          decoration: BoxDecoration(
            color: active ? activeBg : const Color(0xFF1B2742),
            borderRadius: BorderRadius.circular(12),
            border: Border.all(color: active ? activeBorder : const Color(0xFF263554)),
          ),
          alignment: Alignment.center,
          child: Text(
            text,
            style: TextStyle(
              fontSize: 12.5,
              fontWeight: FontWeight.w700,
              color: active ? Colors.white : const Color(0xFF94A3B8),
            ),
          ),
        ),
      ),
    );
  }

  Widget _dutyCard(String title, double duty, String suffix) {
    final pct = (duty * 100).round();
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(title, style: const TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
            const SizedBox(height: 6),
            Text('$pct%$suffix', style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800)),
            const SizedBox(height: 8),
            ClipRRect(
              borderRadius: BorderRadius.circular(4),
              child: LinearProgressIndicator(
                value: duty,
                minHeight: 6,
                backgroundColor: const Color(0xFF0F172A),
                valueColor: const AlwaysStoppedAnimation<Color>(Color(0xFF38BDF8)),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _metricTile(String title, String val) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: const Color(0xFF1B2742),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          Text(title, style: const TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
          const SizedBox(height: 4),
          Text(val, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
        ],
      ),
    );
  }
}

class _LegendDot extends StatelessWidget {
  final Color color;
  final String label;

  const _LegendDot({required this.color, required this.label});

  @override
  Widget build(BuildContext context) {
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Container(width: 9, height: 9, decoration: BoxDecoration(color: color, shape: BoxShape.circle)),
        const SizedBox(width: 4),
        Text(label, style: const TextStyle(fontSize: 11, color: Color(0xFF94A3B8))),
      ],
    );
  }
}
