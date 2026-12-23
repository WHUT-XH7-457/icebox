import 'dart:math' as math;
import 'package:flutter/material.dart';

class TempHistoryChartPainter extends CustomPainter {
  final List<Map<String, dynamic>> points;
  final int? selectedIndex;

  static const double padL = 38.0;
  static const double padR = 12.0;
  static const double padT = 16.0;
  static const double padB = 58.0;

  TempHistoryChartPainter(this.points, {this.selectedIndex});

  static int? findNearestIndex(List<Map<String, dynamic>> points, double localX, double width) {
    if (points.isEmpty) return null;
    final plotW = math.max(10.0, width - padL - padR);
    final ratio = ((localX - padL) / plotW).clamp(0.0, 1.0);
    final minT = (points.first['ts'] as num).toDouble();
    final maxT = math.max(minT + 10.0, (points.last['ts'] as num).toDouble());
    final targetTs = minT + ratio * (maxT - minT);

    int best = 0;
    double bestDiff = double.infinity;
    for (int i = 0; i < points.length; i++) {
      final diff = ((points[i]['ts'] as num).toDouble() - targetTs).abs();
      if (diff < bestDiff) {
        bestDiff = diff;
        best = i;
      }
    }
    return best;
  }

  static String fmtHM(double ts) {
    final dt = DateTime.fromMillisecondsSinceEpoch((ts * 1000).round());
    return '${dt.hour.toString().padLeft(2, '0')}:${dt.minute.toString().padLeft(2, '0')}';
  }

  static String fmtHMS(double ts) {
    final dt = DateTime.fromMillisecondsSinceEpoch((ts * 1000).round());
    return '${dt.hour.toString().padLeft(2, '0')}:${dt.minute.toString().padLeft(2, '0')}:${dt.second.toString().padLeft(2, '0')}';
  }

  @override
  void paint(Canvas canvas, Size size) {
    final bgPaint = Paint()..color = const Color(0xFF0D1527);
    canvas.drawRRect(
      RRect.fromRectAndRadius(Offset.zero & size, const Radius.circular(12)),
      bgPaint,
    );

    if (points.isEmpty) {
      final tp = TextPainter(
        text: const TextSpan(
          text: '正在接收实时采样数据...',
          style: TextStyle(color: Color(0xFF94A3B8), fontSize: 13),
        ),
        textDirection: TextDirection.ltr,
      )..layout();
      tp.paint(canvas, Offset((size.width - tp.width) / 2, (size.height - tp.height) / 2));
      return;
    }

    final plotW = math.max(10.0, size.width - padL - padR);
    final plotH = math.max(10.0, size.height - padT - padB);

    final vals = <double>[];
    for (final p in points) {
      for (final k in const ['t_box', 't1_theory_min', 't_cold', 't_hot', 't_env', 'setpoint']) {
        final v = p[k];
        if (v is num) vals.add(v.toDouble());
      }
    }
    double minY = (vals.isEmpty ? -2.0 : vals.reduce(math.min) - 1.5).floorToDouble();
    double maxY = (vals.isEmpty ? 30.0 : vals.reduce(math.max) + 1.5).ceilToDouble();
    if (maxY - minY < 6.0) maxY = minY + 6.0;

    final minT = (points.first['ts'] as num).toDouble();
    final maxT = math.max(minT + 10.0, (points.last['ts'] as num).toDouble());

    double xOf(double ts) => padL + ((ts - minT) / (maxT - minT)) * plotW;
    double yOf(double v) => padT + (1.0 - (v - minY) / (maxY - minY)) * plotH;

    final gridPaint = Paint()
      ..color = const Color(0xFF1E293B)
      ..strokeWidth = 1.0;

    for (int i = 0; i <= 4; i++) {
      final v = minY + ((maxY - minY) * i) / 4.0;
      final y = yOf(v);
      canvas.drawLine(Offset(padL, y), Offset(size.width - padR, y), gridPaint);
      final tp = TextPainter(
        text: TextSpan(
          text: '${v.toStringAsFixed(0)}°',
          style: const TextStyle(color: Color(0xFF94A3B8), fontSize: 10),
        ),
        textDirection: TextDirection.ltr,
      )..layout();
      tp.paint(canvas, Offset(4, y - tp.height / 2));
    }

    // 横轴时间刻度
    final timeY = padT + plotH + 4.0;
    for (final item in [
      (padL, fmtHM(minT)),
      (padL + plotW / 2 - 14, fmtHM((minT + maxT) / 2)),
      (size.width - padR - 28, fmtHM(maxT)),
    ]) {
      final tp = TextPainter(
        text: TextSpan(text: item.$2, style: const TextStyle(color: Color(0xFF64748B), fontSize: 10)),
        textDirection: TextDirection.ltr,
      )..layout();
      tp.paint(canvas, Offset(item.$1, timeY));
    }

    void drawSeries(String key, Color color, {bool dashed = false, double width = 2.0}) {
      final paint = Paint()
        ..color = color
        ..strokeWidth = width
        ..style = PaintingStyle.stroke
        ..strokeCap = StrokeCap.round;

      final pts = <Offset>[];
      for (final p in points) {
        final v = p[key];
        final ts = p['ts'];
        if (v is num && ts is num) {
          pts.add(Offset(xOf(ts.toDouble()), yOf(v.toDouble())));
        }
      }
      if (pts.isEmpty) return;
      if (pts.length == 1) {
        canvas.drawCircle(pts.first, 2.5, Paint()..color = color);
        return;
      }

      if (!dashed) {
        final path = Path()..moveTo(pts.first.dx, pts.first.dy);
        for (int i = 1; i < pts.length; i++) {
          path.lineTo(pts[i].dx, pts[i].dy);
        }
        canvas.drawPath(path, paint);
      } else {
        for (int i = 0; i < pts.length - 1; i++) {
          final a = pts[i];
          final b = pts[i + 1];
          final mid = Offset((a.dx + b.dx) / 2, (a.dy + b.dy) / 2);
          canvas.drawLine(a, mid, paint);
        }
      }
    }

    drawSeries('setpoint', const Color(0xFFF59E0B), dashed: true, width: 1.6);
    drawSeries('t1_theory_min', const Color(0xFF2DD4BF), dashed: true, width: 2.1);
    drawSeries('t_env', const Color(0xFF22C55E), width: 1.8);
    drawSeries('t_hot', const Color(0xFFEF4444), width: 1.8);
    drawSeries('t_cold', const Color(0xFFA78BFA), width: 1.8);
    drawSeries('t_box', const Color(0xFF38BDF8), width: 2.5);

    // 底部 TEC PWM 占空比柱状条
    final dutyTop = size.height - 26.0;
    const dutyH = 18.0;
    final barPaint = Paint()..color = const Color(0x5538BDF8);
    for (int i = 0; i < points.length; i++) {
      final ts = (points[i]['ts'] as num).toDouble();
      final duty = ((points[i]['tec_duty'] as num?) ?? 0.0).toDouble().clamp(0.0, 1.0);
      final x = xOf(ts);
      final nextX = i + 1 < points.length ? xOf((points[i + 1]['ts'] as num).toDouble()) : x + 3.0;
      final bh = math.max(1.0, duty * dutyH);
      canvas.drawRect(
        Rect.fromLTWH(x, dutyTop + dutyH - bh, math.max(1.5, nextX - x), bh),
        barPaint,
      );
    }

    final pwmTp = TextPainter(
      text: const TextSpan(
        text: 'PWM',
        style: TextStyle(color: Color(0xFF64748B), fontSize: 10),
      ),
      textDirection: TextDirection.ltr,
    )..layout();
    pwmTp.paint(canvas, Offset(4, dutyTop + 3));

    // 选中点十字准星竖线、交点圆点与画布内悬浮气泡
    if (selectedIndex != null && selectedIndex! >= 0 && selectedIndex! < points.length) {
      final pt = points[selectedIndex!];
      final ts = (pt['ts'] as num).toDouble();
      final cx = xOf(ts);

      final dashPaint = Paint()
        ..color = const Color(0x99F1F5F9)
        ..strokeWidth = 1.0;
      for (double y = padT; y < padT + plotH; y += 7.0) {
        canvas.drawLine(Offset(cx, y), Offset(cx, math.min(y + 4.0, padT + plotH)), dashPaint);
      }

      const seriesMeta = [
        ('t_box', 'T1箱内', Color(0xFF38BDF8)),
        ('t1_theory_min', '理论最低', Color(0xFF2DD4BF)),
        ('t_cold', 'T2冷端', Color(0xFFA78BFA)),
        ('t_hot', 'T3热端', Color(0xFFEF4444)),
        ('t_env', 'T4环境', Color(0xFF22C55E)),
        ('setpoint', '目标值', Color(0xFFF59E0B)),
      ];

      for (final m in seriesMeta) {
        final v = pt[m.$1];
        if (v is num) {
          final cy = yOf(v.toDouble());
          canvas.drawCircle(Offset(cx, cy), 4.5, Paint()..color = m.$3);
          canvas.drawCircle(
            Offset(cx, cy),
            4.5,
            Paint()
              ..color = Colors.white
              ..style = PaintingStyle.stroke
              ..strokeWidth = 1.5,
          );
        }
      }

      // 画布内自适应避让悬浮温度卡片
      const boxW = 136.0;
      const boxH = 126.0;
      final bx = (cx + 10 + boxW > size.width - padR)
          ? math.max(padL + 4, cx - boxW - 10)
          : (cx + 10);
      final by = padT + 4.0;

      final cardRect = RRect.fromRectAndRadius(
        Rect.fromLTWH(bx, by, boxW, boxH),
        const Radius.circular(8),
      );
      canvas.drawRRect(cardRect, Paint()..color = const Color(0xEB0F172A));
      canvas.drawRRect(
        cardRect,
        Paint()
          ..color = const Color(0xFF38BDF8)
          ..style = PaintingStyle.stroke
          ..strokeWidth = 1.0,
      );

      final pwmPct = (((pt['tec_duty'] as num?) ?? 0.0).toDouble() * 100).round();
      final etaVal = pt['eta_min'];
      final etaChip = (etaVal is num) ? ' ~${etaVal.round()}m' : '';
      final hdrTp = TextPainter(
        text: TextSpan(
          text: '${fmtHMS(ts)} PWM $pwmPct%$etaChip',
          style: const TextStyle(color: Color(0xFFF1F5F9), fontSize: 10.0, fontWeight: FontWeight.w700),
        ),
        textDirection: TextDirection.ltr,
      )..layout();
      hdrTp.paint(canvas, Offset(bx + 8, by + 6));

      for (int i = 0; i < seriesMeta.length; i++) {
        final m = seriesMeta[i];
        final v = pt[m.$1];
        final valStr = v is num ? '${v.toDouble().toStringAsFixed(1)}℃' : '--';
        final ly = by + 25.0 + i * 16.0;
        canvas.drawRect(Rect.fromLTWH(bx + 8, ly + 3, 6, 6), Paint()..color = m.$3);
        final rowTp = TextPainter(
          text: TextSpan(
            children: [
              TextSpan(text: '${m.$2} ', style: const TextStyle(color: Color(0xFFCBD5E1), fontSize: 10.5)),
              TextSpan(text: valStr, style: const TextStyle(color: Color(0xFFF8FAFC), fontSize: 10.5, fontWeight: FontWeight.w700)),
            ],
          ),
          textDirection: TextDirection.ltr,
        )..layout();
        rowTp.paint(canvas, Offset(bx + 18, ly));
      }
    }
  }

  @override
  bool shouldRepaint(covariant TempHistoryChartPainter oldDelegate) => true;
}
