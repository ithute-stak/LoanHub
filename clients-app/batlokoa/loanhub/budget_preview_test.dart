import 'dart:convert';

import 'package:batlokoa/budget_preview.dart';
import 'package:batlokoa/staff_gateway.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

void main() {
  test('sum declared instalments in cents and reject missing payments', () {
    expect(trackedAmount(['0.10', '0.20']), '0.30');
    expect(trackedAmount([]), '0.00');
    for (final bad in ['', '0', 'NaN', '-10', '1.222', '1e10']) {
      expect(trackedAmount([bad]), isNull);
    }
  });

  testWidgets('retained but undeclared debts block the estimate', (tester) async {
    var calls = 0;
    final client = MockClient((request) async {
      calls++;
      throw StateError('A conflicting debt declaration must not send a request');
    });
    addTearDown(client.close);
    final gateway = SameOriginStaffGateway(client: client,
      origin: Uri.parse('https://example.invalid'),
      csrfToken: () => 'synthetic', browserManagedOrigin: true);
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: BudgetPreview(
      gateway: gateway, branch: '00000000-0000-4000-8000-000000000001',
      instalments: const ['0.30'], hasLoans: false,
    ))));
    expect(find.textContaining('Re-enable existing loans'), findsOneWidget);
    expect(find.text('Estimate'), findsNothing);
    expect(find.byType(TextFormField), findsNothing);
    expect(calls, 0);
  });

  testWidgets('manual estimate uses same-origin gateway and clears on edit', (tester) async {
    final calls = <http.Request>[];
    var session = 'synthetic';
    final client = MockClient((request) async {
      calls.add(request);
      if (calls.length == 2) session = 'replacement';
      return http.Response('{"source":"manual","estimate":"125.50"}', 200,
          headers: {'content-type': 'application/json'});
    });
    addTearDown(client.close);
    final gateway = SameOriginStaffGateway(client: client, origin: Uri.parse('https://example.invalid'),
        csrfToken: () => session, browserManagedOrigin: true);
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: BudgetPreview(
      gateway: gateway, branch: '00000000-0000-4000-8000-000000000001',
      instalments: const ['0.10', '0.20'], hasLoans: true,
    ))));
    final fields = find.byType(TextFormField);
    const amounts = ['5000', '1000', '1', '0', '0', '0.30'];
    for (var i = 0; i < amounts.length; ++i) {
      await tester.ensureVisible(fields.at(i));
      await tester.enterText(fields.at(i), amounts[i]);
    }
    await tester.ensureVisible(find.text('Estimate'));
    await tester.tap(find.text('Estimate'));
    await tester.pumpAndSettle();
    expect(calls.single.url.toString(), 'https://example.invalid/api/v1/staff/clients/registration-budget');
    expect(calls.single.headers['x-csrf-token'], 'synthetic');
    final payload = jsonDecode(calls.single.body) as Map<String, dynamic>;
    expect(payload['tracked'], '0.30');
    expect(payload['dependants'], 1);
    expect(payload.containsKey('company_id'), isFalse);
    expect(find.textContaining('M125.50'), findsOneWidget);
    await tester.ensureVisible(fields.first);
    await tester.enterText(fields.first, '4999');
    await tester.pump();
    expect(find.textContaining('M125.50'), findsNothing);

    // A second response arrives after staff have switched sessions.
    await tester.tap(find.text('Estimate'));
    await tester.pumpAndSettle();
    expect(calls, hasLength(2));
    expect(find.textContaining('M125.50'), findsNothing);
    expect(find.textContaining('Estimate unavailable'), findsOneWidget);
    await tester.tap(find.text('Estimate'));
    await tester.pumpAndSettle();
    expect(calls, hasLength(2));
  });
}
