import 'dart:math' as math;
import 'package:flutter/material.dart';

class TempHistoryChartPainter extends CustomPainter {
  final List<Map<String, dynamic>> points;

  TempHistoryChartPainter(this.points);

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

    const padL = 38.0;
    const padR = 12.0;
    const padT = 14.0;
    const padB = 48.0;
    final plotW = math.max(10.0, size.width - padL - padR);
    final plotH = math.max(10.0, size.height - padT - padB);

    final vals = <double>[];
    for (final p in points) {
      for (final k in const ['t_box', 't_cold', 't_hot', 't_env', 'setpoint']) {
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
    drawSeries('t_env', const Color(0xFF22C55E), width: 1.8);
    drawSeries('t_hot', const Color(0xFFEF4444), width: 1.8);
    drawSeries('t_cold', const Color(0xFFA78BFA), width: 1.8);
    drawSeries('t_box', const Color(0xFF38BDF8), width: 2.5);

    // 底部 TEC PWM 占空比柱状条
    final dutyTop = size.height - 28.0;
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
  }

  @override
  bool shouldRepaint(covariant TempHistoryChartPainter oldDelegate) => true;
}
