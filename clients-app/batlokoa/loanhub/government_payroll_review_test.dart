import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:batlokoa/government_payroll_review.dart';
import 'package:batlokoa/payroll_document.dart';
import 'package:batlokoa/staff_client_registration_screen.dart';
import 'package:batlokoa/staff_gateway.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'budget_preview_test.dart' show matchedResponse;

const branch = '00000000-0000-4000-8000-000000000001';
const details = <String, String>{
  'branch_id': branch, 'national_id': '111111111111',
  'given_names': 'Sample Middle', 'surname': 'Borrower',
  'date_of_birth': '1992-02-29',
};
const staff = StaffSession(role: 'LOAN_OFFICER', companyId: 'synthetic-company',
  branchIds: [branch], companyWide: false);

PayrollDocument fixture(PayrollDocumentKind kind) => PayrollDocument.fromBytes(
    'application/pdf', Uint8List.fromList(utf8.encode('%PDF-1.4\nSYNTHETIC-${kind.name}\n%%EOF')));

http.Response response(Map<String, dynamic> data) =>
    http.Response(jsonEncode(data), 200, headers: {'content-type': 'application/json'});

SameOriginStaffGateway gateway(http.Client client, String? Function() csrf) =>
    SameOriginStaffGateway(client: client, origin: Uri.parse('https://example.invalid'),
      csrfToken: csrf, browserManagedOrigin: true);

Future<void> pick(WidgetTester tester, PayrollDocumentKind kind) async {
  final button = find.byKey(Key('payroll-pick-${kind.name}'));
  await tester.ensureVisible(button);
  await tester.tap(button);
  await tester.pumpAndSettle();
}

Future<void> selectBoth(WidgetTester tester) async {
  final employee = find.byKey(const Key('payroll-employee'));
  await tester.ensureVisible(employee);
  await tester.enterText(employee, '0000421');
  tester.testTextInput.hide();
  await tester.pumpAndSettle();
  await pick(tester, PayrollDocumentKind.identity);
  await pick(tester, PayrollDocumentKind.payslip);
}

Future<void> verify(WidgetTester tester) async {
  await tester.ensureVisible(find.text('Verify payroll'));
  await tester.tap(find.text('Verify payroll'));
  await tester.pumpAndSettle();
}

Future<void> enterRegistration(WidgetTester tester, String field, String value) async {
  final finder = find.byKey(Key('register-$field'));
  await tester.ensureVisible(finder);
  await tester.enterText(finder, value);
  tester.testTextInput.hide();
  await tester.pumpAndSettle();
}

Future<void> next(WidgetTester tester) async {
  await tester.tap(find.byKey(const Key('register-continue')));
  await tester.pumpAndSettle();
}

Future<void> reachGovernment(WidgetTester tester, SameOriginStaffGateway service,
    {PayrollReviewAccess? access, String sectorName = 'Government'}) async {
  await tester.pumpWidget(MaterialApp(home: StaffClientRegistrationScreen(
      staff: staff, gateway: service, payrollReview: access)));
  await tester.pumpAndSettle();
  await enterRegistration(tester, 'national-id', details['national_id']!);
  final check = find.byKey(const Key('register-check-national-id'));
  await tester.ensureVisible(check);
  await tester.tap(check);
  await tester.pumpAndSettle();
  await next(tester);
  await enterRegistration(tester, 'first-name', 'Sample');
  await enterRegistration(tester, 'middle-name', 'Middle');
  await enterRegistration(tester, 'last-name', 'Borrower');
  await enterRegistration(tester, 'phone', '59000000');
  await next(tester);
  await enterRegistration(tester, 'date-of-birth', details['date_of_birth']!);
  await enterRegistration(tester, 'district', 'Maseru');
  await next(tester);
  final sector = find.byKey(const Key('register-employment-type'));
  await tester.ensureVisible(sector);
  await tester.tap(sector);
  await tester.pumpAndSettle();
  await tester.tap(find.text(sectorName).last);
  await tester.pumpAndSettle();
  final employer = find.byKey(const Key('register-employer-group'));
  await tester.ensureVisible(employer);
  await tester.tap(employer);
  await tester.pumpAndSettle();
  await tester.tap(find.textContaining('Synthetic employer').last);
  await tester.pumpAndSettle();
}

http.Response registrationReply(http.Request request) {
  switch (request.url.path) {
    case '/api/v1/staff/clients/registration-branches':
      return response({'branches': [{'id': branch, 'name': 'Synthetic branch'}]});
    case '/api/v1/staff/clients/registration-employers':
      return response({'employers': [{'id': 'synthetic-employer', 'code': 'TEST', 'name': 'Synthetic employer'}]});
    case '/api/v1/staff/clients/national-id-check':
      expect(jsonDecode(request.body), {'national_id': details['national_id'], 'branch_id': branch});
      return response({'status': 'candidate_only', 'may_continue_preparation': true,
        'registration_authorized': false, 'human_review_required': true});
    default:
      throw StateError('Unapproved request: ${request.url.path}');
  }
}

void main() {
  test('bounded document selection verifies basic type and drops retained bytes', () {
    final doc = fixture(PayrollDocumentKind.identity);
    final original = doc.copyBytes();
    original[0] = 0;
    expect(doc.copyBytes()[0], 37);
    expect(doc.filename, 'document.pdf');
    doc.clear();
    expect(doc.copyBytes, throwsStateError);
    expect(() => PayrollDocument.fromBytes('image/png', Uint8List.fromList([37, 80, 68, 70, 45])),
        throwsFormatException);
    expect(() => PayrollDocument.fromBytes('application/pdf', Uint8List(PayrollDocument.maxBytes + 1)),
        throwsFormatException);
    expect(validPayrollRegistration(details), isTrue);
    expect(validPayrollRegistration({...details, 'date_of_birth': '1992-02-30'}), isFalse);
    expect(validPayrollRegistration({...details, 'national_id': '000000000000'}), isFalse);
    expect(validPayrollRegistration({...details, 'company_id': 'untrusted'}), isFalse);
  });

  test('synthetic adapter refuses arbitrary host, unsafe capability and stale session', () async {
    var calls = 0;
    var csrf = 'synthetic-session';
    var capability = {'available': true, 'synthetic_only': false, 'can_submit': false};
    final client = MockClient((request) async {
      calls++;
      if (request.url.path.endsWith('-capability')) return response(capability);
      return response(matchedResponse(DateTime.now().millisecondsSinceEpoch ~/ 1000 + 600));
    });
    addTearDown(client.close);
    final bad = gateway(client, () => csrf);
    expect(await PayrollReviewAccess.discoverSynthetic(bad, branch), isNull);
    expect(calls, 0);
    final service = SameOriginStaffGateway(client: client, origin: Uri.parse('https://batlokoa.co.ls'),
      csrfToken: () => csrf, browserManagedOrigin: true);
    expect(await PayrollReviewAccess.discoverSynthetic(service, branch), isNull);
    capability = {'available': true, 'synthetic_only': true, 'can_submit': false};
    final access = (await PayrollReviewAccess.discoverSynthetic(service, branch))!;
    final identity = fixture(PayrollDocumentKind.identity), payslip = fixture(PayrollDocumentKind.payslip);
    final request = PayrollVerificationRequest(details, '0000421', identity, payslip);
    await expectLater(access.verify(request), throwsFormatException); // Missing scope seal
    expect(calls, 3);
    csrf = 'replacement';
    await expectLater(access.verify(request), throwsFormatException);
    expect(calls, 3);
    identity.clear();
    payslip.clear();
  });

  testWidgets('normal government form exposes no document selection or verifier', (tester) async {
    final client = MockClient((request) async => registrationReply(request));
    addTearDown(client.close);
    await reachGovernment(tester, gateway(client, () => 'synthetic-session'));
    expect(find.textContaining('Payroll verification is not enabled in this review'), findsOneWidget);
    expect(find.byKey(const Key('register-government-payroll')), findsNothing);
    expect(find.text('Estimate monthly affordability'), findsNothing);
  });

  testWidgets('private employment estimate carries exact tracked instalments and clears an idle replaced session',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 1000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    var proof = 'synthetic-session';
    final budgetCalls = <http.Request>[];
    final client = MockClient((request) async {
      if (request.url.path == '/api/v1/staff/clients/registration-budget') {
        budgetCalls.add(request);
        return response({'source': 'manual', 'estimate': '125.50'});
      }
      return registrationReply(request);
    });
    addTearDown(client.close);
    await reachGovernment(tester, gateway(client, () => proof), sectorName: 'Private company');
    Future<void> tap(Finder finder) async {
      await tester.ensureVisible(finder);
      await tester.pumpAndSettle();
      await tester.tap(finder);
      await tester.pumpAndSettle();
    }
    final hasLoans = find.byKey(const Key('register-existing-loans'));
    await tap(hasLoans);
    for (final entry in ['0.10', '0.20'].asMap().entries) {
      await tap(find.text('Add external debt'));
      await enterRegistration(tester, 'debt-${entry.key}-installment_amount', entry.value);
    }
    final open = find.text('Estimate monthly affordability');
    await tap(hasLoans);
    await tap(open);
    expect(find.textContaining('Re-enable existing loans'), findsOneWidget);
    expect(find.text('Estimate'), findsNothing);
    expect(budgetCalls, isEmpty);
    await tap(find.text('Close'));
    await tap(hasLoans);
    await tap(open);
    final dialog = find.byType(AlertDialog);
    final fields = find.descendant(of: dialog, matching: find.byType(TextFormField));
    const amounts = ['5000', '1000', '1', '0', '0', '0.30'];
    expect(fields, findsNWidgets(6));
    for (var i = 0; i < amounts.length; ++i) {
      await tester.ensureVisible(fields.at(i));
      await tester.enterText(fields.at(i), amounts[i]);
    }
    tester.testTextInput.hide();
    await tap(find.text('Estimate'));
    expect(budgetCalls, hasLength(1));
    final request = budgetCalls.single;
    expect(request.headers['x-csrf-token'], 'synthetic-session');
    expect(jsonDecode(request.body), {
      'branch_id': branch, 'tracked': '0.30', 'net': '5000', 'living': '1000',
      'dependants': 1, 'loanhub': '0', 'debt': '0', 'payroll_debt': '0.30',
    });
    expect(find.textContaining('M125.50'), findsOneWidget);
    proof = 'synthetic-replacement';
    await tester.pump(const Duration(seconds: 1));
    await tester.pumpAndSettle();
    expect(find.textContaining('M125.50'), findsNothing);
    expect(find.textContaining('Registration or staff session changed'), findsOneWidget);
    expect(fields, findsNothing);
    expect(find.text('Estimate'), findsNothing);
    await tap(find.text('Close'));
    // A stale visible button may not open a dialog for a replacement session.
    if (open.evaluate().isNotEmpty) await tap(open);
    expect(dialog, findsNothing);
    expect(budgetCalls, hasLength(1));
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('injected government review carries current identity and documents into signed budget only',
      (tester) async {
    final selections = <PayrollDocument>[];
    final budgetCalls = <http.Request>[];
    var verifies = 0;
    final expiry = DateTime.now().millisecondsSinceEpoch ~/ 1000 + 600;
    final matched = {...matchedResponse(expiry), 'review_scope': List.filled(64, 'c').join()};
    final client = MockClient((request) async {
      if (request.url.path == '/api/v1/staff/clients/registration-payroll-capability') {
        expect(jsonDecode(request.body), {'branch_id': branch});
        expect(request.headers['x-csrf-token'], 'synthetic-session');
        return response({'available': true, 'synthetic_only': true, 'can_submit': false});
      }
      if (request.url.path == '/api/v1/staff/clients/registration-payroll-check') {
        verifies++;
        expect(request.headers['content-type'], startsWith('multipart/form-data; boundary='));
        expect(request.headers['x-csrf-token'], 'synthetic-session');
        expect(request.headers.containsKey('authorization'), isFalse);
        expect(request.headers.containsKey('x-company-id'), isFalse);
        for (final field in {...details, 'employee_no': '0000421'}.entries) {
          expect(request.body, contains('name="${field.key}"\r\n\r\n${field.value}'));
        }
        expect(request.body, contains('name="identity"; filename="document.pdf"'));
        expect(request.body, contains('name="payslip"; filename="document.pdf"'));
        expect(request.body, contains('SYNTHETIC-identity'));
        expect(request.body, contains('SYNTHETIC-payslip'));
        return response(matched);
      }
      if (request.url.path == '/api/v1/staff/clients/registration-budget') {
        budgetCalls.add(request);
        return response({'source': 'matched_payslip', 'estimate': '499.95'});
      }
      return registrationReply(request);
    });
    addTearDown(client.close);
    final service = SameOriginStaffGateway(client: client,
      origin: Uri.parse('https://batlokoa.co.ls'), csrfToken: () => 'synthetic-session',
      browserManagedOrigin: true);
    final access = await PayrollReviewAccess.discoverSynthetic(service, branch, pick: (kind) async {
      final doc = fixture(kind);
      selections.add(doc);
      return doc;
    });
    expect(access, isNotNull);
    await reachGovernment(tester, service, access: access);
    final open = find.byKey(const Key('register-government-payroll'));
    await tester.ensureVisible(open);
    await tester.tap(open);
    await tester.pumpAndSettle();
    expect(find.text('Government payroll verification'), findsOneWidget);
    expect(tester.widget<FilledButton>(find.widgetWithText(FilledButton, 'Verify payroll')).onPressed, isNull);
    await selectBoth(tester);
    // Replace and remove are real state transitions; owned bytes are discarded.
    await pick(tester, PayrollDocumentKind.payslip);
    expect(selections[1].copyBytes, throwsStateError);
    final remove = find.byKey(const Key('payroll-remove-payslip'));
    await tester.ensureVisible(remove);
    await tester.tap(remove);
    await tester.pumpAndSettle();
    expect(selections[2].copyBytes, throwsStateError);
    expect(tester.widget<FilledButton>(find.widgetWithText(FilledButton, 'Verify payroll')).onPressed, isNull);
    await pick(tester, PayrollDocumentKind.payslip);
    await verify(tester);
    expect(verifies, 1);
    expect(find.textContaining('M2999.90'), findsOneWidget);
    expect(find.text('Monthly take-home pay (M)'), findsNothing);
    for (final doc in selections) {
      expect(doc.copyBytes, throwsStateError);
    }
    final fields = find.descendant(of: find.byType(AlertDialog), matching: find.byType(TextFormField));
    const amounts = ['500', '2', '300', '100', '100'];
    expect(fields, findsNWidgets(5));
    for (var i = 0; i < amounts.length; ++i) {
      await tester.ensureVisible(fields.at(i));
      await tester.enterText(fields.at(i), amounts[i]);
    }
    await tester.ensureVisible(find.text('Estimate'));
    await tester.tap(find.text('Estimate'));
    await tester.pumpAndSettle();
    expect(budgetCalls, hasLength(1));
    final payload = jsonDecode(budgetCalls.single.body) as Map<String, dynamic>;
    expect(payload['payroll'], matched['income']);
    expect(payload['review_scope'], matched['review_scope']);
    expect(payload['branch_id'], branch);
    for (final private in ['net', 'national_id', 'employee_no', 'company_id', 'identity', 'payslip']) {
      expect(payload.containsKey(private), isFalse);
    }
    expect(find.textContaining('M499.95'), findsOneWidget);
    await tester.tap(find.text('Close'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(open);
    await tester.tap(open);
    await tester.pumpAndSettle();
    expect(find.text('Not selected'), findsNWidgets(2));
    expect(find.textContaining('M499.95'), findsNothing);
    expect(verifies, 1);
    await tester.tap(find.text('Close'));
    await tester.pumpAndSettle();
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('mismatch and expired or incomplete proof do not open affordability', (tester) async {
    final expiry = DateTime.now().millisecondsSinceEpoch ~/ 1000 - 1;
    var attempts = 0;
    var calls = 0;
    final client = MockClient((request) async {
      calls++;
      throw StateError('No budget request without a matched current receipt');
    });
    addTearDown(client.close);
    final access = PayrollReviewAccess(
      pick: (kind) async => fixture(kind),
      verify: (_) async {
        attempts++;
        return attempts == 1 ? {'ok': false} : attempts == 2 ? matchedResponse(expiry)
            : {'ok': true, 'income': null};
      });
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: GovernmentPayrollReview(
      gateway: gateway(client, () => 'synthetic-session'), access: access,
      registration: details, scopeCurrent: () => true, instalments: const [], hasLoans: false))));
    await selectBoth(tester);
    for (var i = 0; i < 3; i++) {
      await verify(tester);
      expect(find.textContaining('Payslip not verified'), findsOneWidget);
      expect(find.text('Estimate'), findsNothing);
    }
    expect(calls, 0);
    expect(attempts, 3);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('late verification is discarded on session or registration replacement', (tester) async {
    var session = 'synthetic-session';
    var current = true;
    final documents = <PayrollDocument>[];
    final pending = Completer<Map<String, dynamic>>();
    final client = MockClient((_) async => throw StateError('No estimate allowed'));
    addTearDown(client.close);
    final access = PayrollReviewAccess(pick: (kind) async {
      final doc = fixture(kind);
      documents.add(doc);
      return doc;
    }, verify: (_) => pending.future);
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: GovernmentPayrollReview(
      gateway: gateway(client, () => session), access: access,
      registration: details, scopeCurrent: () => current, instalments: const [], hasLoans: false))));
    await selectBoth(tester);
    await verify(tester);
    session = 'replacement';
    current = false;
    await tester.pump(const Duration(seconds: 1));
    expect(find.textContaining('staff session changed'), findsOneWidget);
    for (final doc in documents) {
      expect(doc.copyBytes, throwsStateError);
    }
    pending.complete(matchedResponse(DateTime.now().millisecondsSinceEpoch ~/ 1000 + 600));
    await tester.pumpAndSettle();
    expect(find.textContaining('M2999.90'), findsNothing);
    expect(find.text('Estimate'), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });
}
