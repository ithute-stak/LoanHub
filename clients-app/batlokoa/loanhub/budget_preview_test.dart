import 'dart:convert';

import 'package:batlokoa/budget_preview.dart';
import 'package:batlokoa/staff_gateway.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

Map<String, dynamic> matchedResponse(int expiry) {
  final receipt = '$expiry.${List.filled(64, 'a').join()}';
  return {
    'ok': true, 'proof': receipt, 'expires_at': expiry,
    'income': <String, dynamic>{
      'gross': '4500.01', 'net': '2999.90', 'deductions': '1500.11',
      'receipt': receipt, 'signature': List.filled(64, 'b').join(),
    },
  };
}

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
    await tester.pumpWidget(const SizedBox.shrink());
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
    expect(calls.single.followRedirects, isFalse);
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
    expect(find.textContaining('Registration or staff session changed'), findsOneWidget);
    expect(find.text('Estimate'), findsNothing);
    expect(find.byType(TextFormField), findsNothing);
    // Even a later cookie change back does not restore the old dialog.
    session = 'synthetic';
    await tester.pump(const Duration(seconds: 1));
    expect(find.text('Estimate'), findsNothing);
    expect(calls, hasLength(2));
    await tester.pumpWidget(const SizedBox.shrink());
  });

  test('matched proof must bind the verified balanced income and expiry', () {
    const expiry = 2000000060;
    final response = matchedResponse(expiry);
    final payroll = MatchedPayroll.fromVerification(response);
    expect(payroll.net, '2999.90');
    expect(payroll.currentAt(DateTime.fromMillisecondsSinceEpoch(expiry * 1000 - 1)), isTrue);
    expect(payroll.currentAt(DateTime.fromMillisecondsSinceEpoch(expiry * 1000)), isFalse);
    for (final change in <Map<String, dynamic>>[
      {'ok': false}, {'proof': 'mismatch'}, {'expires_at': expiry + 1},
      {'income': null}, {'income': {...response['income'], 'net': '2999.91'}},
      {'income': {...response['income'], 'secret': 'unexpected'}},
      {'income': {...response['income'], 'signature': 'invalid'}},
    ]) {
      expect(() => MatchedPayroll.fromVerification({...response, ...change}), throwsFormatException);
    }
  });

  testWidgets('government estimate cannot fall back to manually entered income', (tester) async {
    var calls = 0;
    final client = MockClient((request) async {
      calls++;
      throw StateError('Missing proof cannot produce an estimate');
    });
    addTearDown(client.close);
    final gateway = SameOriginStaffGateway(client: client, origin: Uri.parse('https://example.invalid'),
        csrfToken: () => 'synthetic', browserManagedOrigin: true);
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: BudgetPreview(
      gateway: gateway, branch: 'branch', instalments: const [], hasLoans: false,
      requiresMatchedPayroll: true,
    ))));
    expect(find.textContaining('cannot be replaced with manual income'), findsOneWidget);
    expect(find.byType(TextFormField), findsNothing);
    expect(find.text('Estimate'), findsNothing);
    expect(calls, 0);
  });

  testWidgets('matched government estimate sends signed envelope with no manual net and expires',
      (tester) async {
    const expiry = 2000000060;
    var now = DateTime.fromMillisecondsSinceEpoch((expiry - 60) * 1000);
    final response = matchedResponse(expiry);
    final payroll = MatchedPayroll.fromVerification(response);
    final calls = <http.Request>[];
    final client = MockClient((request) async {
      calls.add(request);
      return http.Response('{"source":"matched_payslip","estimate":"499.95"}', 200,
          headers: {'content-type': 'application/json'});
    });
    addTearDown(client.close);
    final gateway = SameOriginStaffGateway(client: client, origin: Uri.parse('https://example.invalid'),
        csrfToken: () => 'synthetic', browserManagedOrigin: true);
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: BudgetPreview(
      gateway: gateway, branch: 'branch', instalments: const ['600.00'], hasLoans: true,
      requiresMatchedPayroll: true, payroll: payroll, clock: () => now,
    ))));
    expect(find.textContaining('M2999.90'), findsOneWidget);
    expect(find.text('Monthly take-home pay (M)'), findsNothing);
    final fields = find.byType(TextFormField);
    expect(fields, findsNWidgets(5));
    const amounts = ['500', '2', '300', '100', '400'];
    for (var i = 0; i < amounts.length; ++i) {
      await tester.ensureVisible(fields.at(i));
      await tester.enterText(fields.at(i), amounts[i]);
    }
    await tester.ensureVisible(find.text('Estimate'));
    await tester.tap(find.text('Estimate'));
    await tester.pumpAndSettle();
    final payload = jsonDecode(calls.single.body) as Map<String, dynamic>;
    expect(calls.single.followRedirects, isFalse);
    expect(payload['payroll'], response['income']);
    expect(payload.containsKey('net'), isFalse);
    expect(payload['tracked'], '600.00');
    expect(find.textContaining('M499.95'), findsOneWidget);
    now = DateTime.fromMillisecondsSinceEpoch(expiry * 1000);
    await tester.pump(const Duration(seconds: 1));
    expect(find.textContaining('M499.95'), findsNothing);
    expect(find.textContaining('missing or expired payroll proof'), findsOneWidget);
    expect(find.text('Estimate'), findsNothing);
    expect(calls, hasLength(1));
    await tester.pumpWidget(const SizedBox.shrink());
  });

  test('unknown-length estimate response is bounded across chunks', () async {
    final valid = http.StreamedResponse(
      Stream.fromIterable([utf8.encode('{"source":'), utf8.encode('"manual"}')]),
      200, headers: {'content-type': 'application/json'});
    expect(await readBoundedBudgetResponse(valid), '{"source":"manual"}');
    final oversized = http.StreamedResponse(
      Stream.fromIterable([List<int>.filled(2048, 32), List<int>.filled(2049, 32)]),
      200, headers: {'content-type': 'application/json'});
    await expectLater(readBoundedBudgetResponse(oversized), throwsFormatException);
  });

  testWidgets('payroll estimate refuses redirects and oversized response bodies', (tester) async {
    const expiry = 2000000060;
    final now = DateTime.fromMillisecondsSinceEpoch((expiry - 60) * 1000);
    var calls = 0;
    final client = MockClient((request) async {
      ++calls;
      expect(request.followRedirects, isFalse);
      const body = '{"source":"matched_payslip","estimate":"499.95"}';
      return calls == 1
          ? http.Response(body, 307, headers: {
            'content-type': 'application/json', 'location': 'https://example.invalid/redirect'})
          : http.Response(body + List.filled(4096, ' ').join(), 200,
              headers: {'content-type': 'application/json'});
    });
    addTearDown(client.close);
    final gateway = SameOriginStaffGateway(client: client, origin: Uri.parse('https://example.invalid'),
        csrfToken: () => 'synthetic', browserManagedOrigin: true);
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: BudgetPreview(
      gateway: gateway, branch: 'branch', instalments: const ['600.00'], hasLoans: true,
      requiresMatchedPayroll: true,
      payroll: MatchedPayroll.fromVerification(matchedResponse(expiry)), clock: () => now,
    ))));
    final fields = find.byType(TextFormField);
    const amounts = ['500', '2', '300', '100', '400'];
    for (var i = 0; i < amounts.length; ++i) {
      await tester.ensureVisible(fields.at(i));
      await tester.enterText(fields.at(i), amounts[i]);
    }
    for (var i = 0; i < 2; ++i) {
      await tester.ensureVisible(find.text('Estimate'));
      await tester.tap(find.text('Estimate'));
      await tester.pump();
      // Stream cancellation on the oversized response may finish after the
      // initial settled frame. Wait for the actual response/error frame,
      // not the presence or absence of a scheduled animation.
      final unavailable = find.textContaining('Estimate unavailable');
      for (var frame = 0; frame < 20 && unavailable.evaluate().isEmpty; ++frame) {
        await tester.pump(const Duration(milliseconds: 100));
      }
      expect(calls, i + 1);
      expect(find.textContaining('M499.95'), findsNothing);
      expect(unavailable, findsOneWidget, reason: 'Reject attempt ${i + 1} must clear busy state');
      await tester.pumpAndSettle();
    }
    expect(calls, 2);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('late or wrong-source payroll results are never displayed', (tester) async {
    const expiry = 2000000060;
    var now = DateTime.fromMillisecondsSinceEpoch((expiry - 60) * 1000);
    var calls = 0;
    final client = MockClient((request) async {
      calls++;
      if (calls == 2) now = DateTime.fromMillisecondsSinceEpoch(expiry * 1000);
      return http.Response(calls == 1
          ? '{"source":"manual","estimate":"499.95"}'
          : '{"source":"matched_payslip","estimate":"499.95"}', 200,
          headers: {'content-type': 'application/json'});
    });
    addTearDown(client.close);
    final gateway = SameOriginStaffGateway(client: client, origin: Uri.parse('https://example.invalid'),
        csrfToken: () => 'synthetic', browserManagedOrigin: true);
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: BudgetPreview(
      gateway: gateway, branch: 'branch', instalments: const ['600.00'], hasLoans: true,
      requiresMatchedPayroll: true,
      payroll: MatchedPayroll.fromVerification(matchedResponse(expiry)), clock: () => now,
    ))));
    final fields = find.byType(TextFormField);
    const amounts = ['500', '2', '300', '100', '400'];
    for (var i = 0; i < amounts.length; ++i) {
      await tester.ensureVisible(fields.at(i));
      await tester.enterText(fields.at(i), amounts[i]);
    }
    await tester.ensureVisible(find.text('Estimate'));
    await tester.tap(find.text('Estimate'));
    await tester.pumpAndSettle();
    expect(find.textContaining('M499.95'), findsNothing);
    expect(find.textContaining('Estimate unavailable'), findsOneWidget);
    await tester.tap(find.text('Estimate'));
    await tester.pumpAndSettle();
    expect(find.textContaining('M499.95'), findsNothing);
    expect(find.text('Estimate'), findsNothing);
    expect(calls, 2);
    await tester.pumpWidget(const SizedBox.shrink());
  });
}
