import 'package:flutter_test/flutter_test.dart';
import 'package:tec11_app/main.dart';

void main() {
  testWidgets('TEC-11 App renders title and door status banner', (WidgetTester tester) async {
    await tester.pumpWidget(const Tec11App());
    expect(find.text('TEC-11 智能恒温冷藏箱'), findsOneWidget);
    expect(find.textContaining('箱门'), findsWidgets);
  });
}
