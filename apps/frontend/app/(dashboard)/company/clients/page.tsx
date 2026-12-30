"use client";

import {
  hasLetters, incomeIssues, needsRegularIncome, pastBirthDate, registrationDebtErrors,
  registrationPhoneKey, registrationTrackerError, validDocumentNumber, validRegistrationEmail,
} from "@/lib/registration-validation";
import { forgetSubmission, rememberSubmission } from "@/lib/registration-recovery";
import { RegistrationRecoveryNotice } from "@/components/clients/registration-recovery-notice";
import { maskedIdentifier, RegistrationPrivateValue } from "@/components/clients/registration-private-value";
import { RegistrationErrors, type RegistrationIssue } from "@/components/clients/registration-errors";
import { registrationFileError } from "@/lib/registration-documents";
import { RegistrationIncome, budgetExplanation, incomeDiscrepancy, type Budget, type BudgetInputs, type MatchedIncome } from "@/components/clients/registration-income";
import { RegistrationIdScan } from "@/components/clients/registration-id-scan";
import { NewLoanDocumentPanel, type LoanSelection } from "@/components/clients/new-loan-documents";

import { loanKinChange, loanNextOfKin } from "@/lib/loan-next-of-kin";

import Link from "next/link";
import { useReduxTableField } from "@/store/hooks/useReduxTableField";
import { useRouter } from "next/navigation";
import {
  useCallback,
  useEffect,
  useEffectEvent,
  useMemo,
  useState,
  useRef,
  type FormEvent,
  type ReactNode,
} from "react";
import {
  BadgeCheck,
  Banknote,
  BookOpenCheck,
  BriefcaseBusiness,
  Check,
  ChevronLeft,
  ChevronRight,
  CircleDollarSign,
  CircleCheckBig,
  ClipboardCheck,
  ContactRound,
  FileText,
  IdCard,
  LoaderCircle,
  LockKeyhole,
  MapPin,
  Maximize2,
  Landmark,
  PackagePlus,
  Plus,
  Phone,
  RefreshCcw,
  ShieldCheck,
  Sparkles,
  TriangleAlert,
  UserRound,
  UserRoundPlus,
  UsersRound,
} from "lucide-react";

import { branchApi } from "@/api/branch";
import { useTenant } from "@/provider/tenantProvider";
import { useAppSelector } from "@/store/hooks";
import { expenseManagementApi } from "@/api/expenseManagement";
import {
  checkCompanyClientExistingLoans,
  checkRegistrationContacts,
  checkRegistrationOutcome,
  createInternalClientLoanRequest,
  getCompanyClientPortfolioInsights,
  getLoanNextOfKin,
  readClientRegister,
  openCompanyClientAccount,
  type RegistrationFiles,
  settleCompanyClientOpeningFee,
} from "@/api/companyClients";
import { listLoanProducts } from "@/api/loanProducts";
import { calculateLoan } from "@/api/loans";
import { registerPainted } from "@/lib/register-startup";
import { api } from "@/lib/api";
import { MicroLoanPreview } from "@/components/loans/micro-loan-preview";
import { CompanyClientDirectoryWorkspace } from "@/components/clients/company-client-directory-workspace";
import { CompanyClientProfileDialog } from "@/components/clients/company-client-profile-dialog";
import { ClientBankingRegistrationStep } from "@/components/clients/client-banking-registration-step";
import { EmployerGroupRegistrationField } from "@/components/clients/employer-group-registration-field";
import {
  ExternalDebtRegistrationFields,
  activeExternalDebtBalance,
  monthlyExternalDebtCommitment,
} from "@/components/clients/external-debt-registration-fields";
import { InstallmentDueDateFields, installmentDueDatesComplete, resizeInstallmentDueDates, generatePaydayInstallmentDueDates } from "@/components/loans/installment-due-date-fields";
import { DEFAULT_PAYMENT_METHOD_OPTIONS, EMPTY_PAYMENT_EVIDENCE, PaymentMethodFields, type PaymentEvidence } from "@/components/payments/payment-method-fields";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { CustomDialog } from "@/components/ui/custom-dialog";
import { DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { LoadingButton } from "@/components/ui/loading-button";
import { PageLoader } from "@/components/ui/page-loader";
import { Progress } from "@/components/ui/progress";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Separator } from "@/components/ui/separator";
import { SuggestionSearch } from "@/components/ui/suggestion-search";
import { StickyFilterBar } from "@/components/ui/sticky-filter-bar";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { formatDate, formatMoney, titleCase } from "@/lib/format";
import type { Branch } from "@/types/branch";
import type {
  AssistedCompanyClientCreate,
  ClientNextOfKin,
  CompanyClient,
  CompanyClientCaseEntry,
  CompanyClientExistingLoanCheck,
  CompanyClientExternalDebtInput,
  CompanyClientPortfolioInsights,
  InternalClientLoanRequestCreate,
} from "@/types/companyClient";
import type { PaymentMethodOption } from "@/types/expenseManagement";
import type { MicroLoanCalculation } from "@/types/loan";
import type { LoanProduct } from "@/types/loanProduct";
import { getErrorMessage } from "@/utils/apiError";
import { toast } from "@/utils/toast";
import { registrationBankErrors } from "@/lib/banking";
import {
  GLOBAL_BORROWER_LOOKUP_EVENT,
  type GlobalBorrowerLookupDetail,
} from "@/utils/borrowerLookup";

const emptyClient: AssistedCompanyClientCreate = {
  next_of_kin: { name: "", relationship: "", phone: "", address: "" },
  branch_id: null,
  email: null,
  phone: "",
  temporary_password: "",
  first_name: "",
  middle_name: null,
  last_name: "",
  gender: "male",
  date_of_birth: "",
  national_id: null,
  passport_number: null,
  marital_status: null,
  nationality: "Mosotho",
  district: "",
  town_or_village: null,
  physical_address: null,
  employment_status: "employed",
  employment_type: null,
  cdas_employee_number: null,
  employer_name: null,
  employer_group_id: null,
  new_employer_group: null,
  income_day: null,
  job_title: null,
  monthly_income: null,
  salary_date: null,
  has_existing_loans: false,
  existing_loan_total: 0,
  consent_to_share_profile: false,
  consent_to_credit_checks: false,
  bank_account: null,
  external_debts: [],
};

const emptyLoan: InternalClientLoanRequestCreate = {
  branch_id: null,
  product_id: null,
  requested_amount: 0,
  term_count: 3,
  repayment_type: "monthly",
  purpose: null,
  installment_due_dates: resizeInstallmentDueDates([], 3),
};

const CLIENT_STEPS = [
  {
    title: "Personal details",
    shortTitle: "Personal",
    description: "Name and contact details",
    icon: ContactRound,
  },
  {
    title: "Identity and address",
    shortTitle: "Identity",
    description: "Identity verification and residence",
    icon: IdCard,
  },
  {
    title: "Employment and loans",
    shortTitle: "Affordability",
    description: "Income, employment and existing debt",
    icon: BriefcaseBusiness,
  },
  {
    title: "Banking details",
    shortTitle: "Banking",
    description: "Bank account and salary-payment details",
    icon: Landmark,
  },
  {
    title: "Next of kin",
    shortTitle: "Next of kin",
    description: "Relationship and contact details",
    icon: UsersRound,
  },
  {
    title: "Documents, consent and review",
    shortTitle: "Review",
    description: "Documents, login access and consent",
    icon: ClipboardCheck,
  },
] as const;

type ClientStep = 0 | 1 | 2 | 3 | 4 | 5;

type DirectoryFilters = {
  loanStatus: string;
  employmentStatus: string;
  employer: string;
  branchId: string;
  openingFeeStatus: string;
  dueWindow: string;
  salaryWindow: string;
  bankState: string;
  loanState: string;
  bankLast4: string;
  overdueOnly: boolean;
  groupBy: "none" | "employment" | "employer";
};

const EMPTY_DIRECTORY_FILTERS: DirectoryFilters = {
  loanStatus: "all",
  employmentStatus: "all",
  employer: "all",
  branchId: "all",
  openingFeeStatus: "all",
  dueWindow: "all",
  salaryWindow: "all",
  bankState: "all",
  loanState: "all",
  bankLast4: "",
  overdueOnly: false,
  groupBy: "none",
};

const LAST_CLIENT_STEP = CLIENT_STEPS.length - 1;

function optional(value: string | null | undefined): string | null {
  const normalized = String(value ?? "").trim();
  return normalized || null;
}

function daysUntil(value: string | null | undefined): number | null {
  if (!value) return null;
  const target = new Date(`${String(value).slice(0, 10)}T00:00:00`);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  if (Number.isNaN(target.getTime())) return null;
  return Math.round((target.getTime() - today.getTime()) / 86_400_000);
}

function withinWindow(value: string | null | undefined, windowValue: string): boolean {
  if (windowValue === "all") return true;
  const days = daysUntil(value);
  if (days === null) return false;
  const windowDays = Number(windowValue);
  return days >= 0 && days <= windowDays;
}

function clientPaydaySchedule(client: CompanyClient, count: number): string[] {
  const fallbackDay = client.income_day ?? (client.salary_date && /^\d{1,2}$/.test(client.salary_date) ? Number(client.salary_date) : null);
  return generatePaydayInstallmentDueDates(client.next_salary_pay_date, fallbackDay, count);
}

export default function CompanyClientsPage() {
  const router = useRouter();
  const { activeCompanyId, activeBranchId, activeRole } = useTenant();
  const currentUserId = useAppSelector((state) => state.auth.user?.id ?? null);
  const scopeKey = JSON.stringify([currentUserId, activeCompanyId, activeBranchId, activeRole]);
  const [clients, setClients] = useState<CompanyClient[]>([]);
  const [branches, setBranches] = useState<Branch[]>([]);
  const [products, setProducts] = useState<LoanProduct[]>([]);
  const [directoryFailed, setDirectoryFailed] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const pendingDirectory = useRef<ReturnType<typeof readClientRegister> | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadedScopeKey, setLoadedScopeKey] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [search, setSearch] = useReduxTableField("clients-page", "search", "");
  const [directoryFilters, setDirectoryFilters] = useReduxTableField<DirectoryFilters>("clients-page", "filters", EMPTY_DIRECTORY_FILTERS);
  const [directoryOpen, setDirectoryOpen] = useState(false);
  const [directoryInitialSearch, setDirectoryInitialSearch] = useState("");
  const [directoryPage, setDirectoryPage] = useReduxTableField("clients-page", "page", 1);
  const [directoryPageSize, setDirectoryPageSize] = useReduxTableField("clients-page", "pageSize", 15);
  const [portfolioInsights, setPortfolioInsights] = useState<CompanyClientPortfolioInsights | null>(null);
  const [discardRequest, setDiscardRequest] = useState<{ scope: string; nextId: string | null } | null>(null);
  const [scanPending, setScanPending] = useState(false);
  const [clientDialog, setClientDialog] = useState(false);
  const [loanFiles, setLoanFiles] = useState<LoanSelection | null>(null);
  const [loanDialog, setLoanDialog] = useState(false);
  const [feeDialog, setFeeDialog] = useState(false);
  const [settlingFee, setSettlingFee] = useState(false);
  const [feeClient, setFeeClient] = useState<CompanyClient | null>(null);
  const [feeEvidence, setFeeEvidence] = useState<PaymentEvidence>(EMPTY_PAYMENT_EVIDENCE);
  const [paymentMethods, setPaymentMethods] = useState<PaymentMethodOption[]>(DEFAULT_PAYMENT_METHOD_OPTIONS);
  const [selectedClient, setSelectedClient] = useState<CompanyClient | null>(null);
  const [profileClient, setProfileClient] = useState<CompanyClient | null>(null);
  useEffect(() => {
    const requestedId = new URLSearchParams(window.location.search).get("client");
    if (!requestedId || loading) return;
    const matching = clients.find(client => client.id === requestedId || client.borrower_id === requestedId);
    if (matching) setProfileClient(matching);
  }, [clients, loading]);
  const [clientForm, setClientForm] = useState<AssistedCompanyClientCreate>(emptyClient);
  const [quickKin, setQuickKin] = useState<QuickKin | null>(null);
  const [loanForm, setLoanForm] = useState<InternalClientLoanRequestCreate>(emptyLoan);
  const [calculation, setCalculation] = useState<MicroLoanCalculation | null>(null);
  const [calculating, setCalculating] = useState(false);
  const [existingLoanCheck, setExistingLoanCheck] = useState<CompanyClientExistingLoanCheck | null>(null);
  const [existingLoanCheckStatus, setExistingLoanCheckStatus] = useState<"idle" | "checking" | "ready" | "error">("idle");
  const [existingLoanCheckError, setExistingLoanCheckError] = useState<string | null>(null);
  const [existingLoanCheckNonce, setExistingLoanCheckNonce] = useState(0);
  const lookupRequest = useRef<AbortController | null>(null);
  const editingIdentity = useRef<"national_id" | "passport_number" | null>(null);
  const [scanGeneration, setScanGeneration] = useState(0);
  const [registrationFiles, setRegistrationFiles] = useState<RegistrationFiles>({});
  const [identityChoice, setIdentityChoice] = useState<"national_id" | "passport" | null>(null);
  const identityType = identityChoice ?? (clientForm.passport_number && !clientForm.national_id ? "passport" : "national_id");
  const [editingReview, setEditingReview] = useState(false);
  const [clientStep, setClientStep] = useState<ClientStep>(0);
  const [clientStepErrors, setClientStepErrors] = useState<RegistrationIssue[]>([]);
  const [cdasVerification, setCdasVerification] = useState<{number: string; proof?: string; income?: MatchedIncome | null; expiresAt?: number; nationalId?: string; branch?: string | null; status: "idle" | "checking" | "verified" | "invalid"; message: string | null}>({number: "", status: "idle", message: null});
  const submissionPending = useRef(false);
  const registrationAttempt = useRef<string | null>(null);
  const [recovery, setRecovery] = useState<"checking" | "pending" | "unknown" | "not_found" | null>(null);
  const recoveryLocked = recovery !== null && recovery !== "not_found";
  const confirmPassword = useRef<HTMLInputElement>(null);
  const contactRequest = useRef<AbortController | null>(null);
  const [checkingContacts, setCheckingContacts] = useState(false);

  useEffect(() => () => {
    contactRequest.current?.abort();
  }, [clientForm, clientStep, clientDialog, scopeKey]);

  const documentRequest = useRef<AbortController | null>(null);
  const [checkingDocument, setCheckingDocument] = useState(false);
  useEffect(() => () => {
    documentRequest.current?.abort();
  }, [clientStep, clientDialog, scopeKey, scanGeneration]);

  const [debtRevision, setDebtRevision] = useState(0);
  const [budgetReview, setBudgetReview] = useState<{ context: object; inputs: BudgetInputs; summary?: Budget } | null>(null);
  const [payRevision, setPayRevision] = useState(0);
  // Track provenance only in this draft. Never put OCR flags in the registration payload.
  const fromPayslip = useRef({ income: false, employee: false });

  function applyPayslipIncome(value: number) {
    fromPayslip.current.income = true;
    updateClient("monthly_income", value);
  }

  function applyPayslipEmployee(value: string) {
    fromPayslip.current.employee = true;
    updateClient("cdas_employee_number", value);
    void verifyPayroll(value);
  }

  function editMonthlyIncome(value: number | null) {
    fromPayslip.current.income = false;
    updateClient("monthly_income", value);
  }

  function clearPayslipValues() {
    const { income, employee } = fromPayslip.current;
    fromPayslip.current = { income: false, employee: false };
    invalidateCdasVerification();
    setPayRevision(value => value + 1);
    if (!income && !employee) return;
    setClientForm(current => ({
      ...current,
      ...(income ? { monthly_income: null } : {}),
      ...(employee ? { cdas_employee_number: null } : {}),
      consent_to_share_profile: false,
      consent_to_credit_checks: false,
    }));
    toast.info("Values copied from the previous payslip were cleared. Review the employment details.");
  }

  function changeAttachment(key: keyof RegistrationFiles, file?: File) {
    if (key === "identity") invalidateCdasVerification();
    if (key === "payslip") clearPayslipValues();
    setRegistrationFiles(current => ({ ...current, [key]: file }));
    setClientForm(current => ({ ...current, consent_to_share_profile: false, consent_to_credit_checks: false }));
    setClientStepErrors([]);
  }

  async function selectAttachment(key: keyof RegistrationFiles, file: File, label: string) {
    if (documentRequest.current || submissionPending.current) return;
    const controller = new AbortController();
    documentRequest.current = controller;
    setCheckingDocument(true);
    try {
      const error = await registrationFileError(file);
      if (controller.signal.aborted) return;
      if (error) {
        const kept = registrationFiles[key] ? " The previous attachment is still selected." : "";
        toast.error(label + " — " + error + kept);
        return;
      }
      changeAttachment(key, file);
    } finally {
      if (documentRequest.current === controller) {
        documentRequest.current = null;
        setCheckingDocument(false);
      }
    }
  }

  const cdasVerificationSequence = useRef(0);
  const governmentEmployeeNumber = String(clientForm.cdas_employee_number ?? "").trim();
  const payslipRequired = existingLoanCheck?.borrower_found ? Boolean(existingLoanCheck.payslip_required)
    : clientForm.employment_status === "employed" && clientForm.employment_type === "government";
  const cdasVerificationBlocked = payslipRequired && !(governmentEmployeeNumber && cdasVerification.status === "verified"
    && cdasVerification.number === governmentEmployeeNumber && cdasVerification.proof
    && cdasVerification.branch === clientForm.branch_id && identityType === "national_id"
    && cdasVerification.nationalId === clientForm.national_id?.trim());

  useEffect(() => {
    const {proof, expiresAt} = cdasVerification;
    if (!proof || !expiresAt) return;
    function expire() {
      setCdasVerification(current => current.proof === proof
        ? {number: current.number, status: "invalid", message: "CDAS confirmation expired. Verify the payslip again."}
        : current);
    }
    // Suspended tabs can defer their timers. Check the deadline again when
    // staff return so Step 3 and Step 6 cannot keep showing expired evidence.
    const recheckExpiry = () => {
      if (expiresAt <= Date.now()) expire();
    };
    const timer = window.setTimeout(expire, Math.max(0, expiresAt - Date.now()));
    window.addEventListener("focus", recheckExpiry);
    document.addEventListener("visibilitychange", recheckExpiry);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("focus", recheckExpiry);
      document.removeEventListener("visibilitychange", recheckExpiry);
    };
  }, [cdasVerification]);

  function invalidateCdasVerification() {
    cdasVerificationSequence.current += 1;
    setCdasVerification({number: "", status: "idle", message: null});
  }

  async function verifyPayroll(number = governmentEmployeeNumber) {
    if (!payslipRequired) return;
    const sequence = ++cdasVerificationSequence.current;
    const {identity, payslip} = registrationFiles;
    const nationalId = clientForm.national_id?.trim();
    if (!number || !identity || !payslip || !nationalId || identityType !== "national_id") {
      setCdasVerification({number, status: "invalid", message: "Scan the national ID in Step 1, attach one payslip and enter the employee number."});
      return;
    }
    setCdasVerification({number, status: "checking", message: null});
    try {
      const body = new FormData();
      body.append("employee_no", number);
      body.append("national_id", nationalId);
      body.append("given_names", [clientForm.first_name, clientForm.middle_name].filter(Boolean).join(" "));
      body.append("surname", clientForm.last_name);
      body.append("date_of_birth", clientForm.date_of_birth);
      body.append("identity", identity);
      body.append("payslip", payslip);
      if (clientForm.branch_id) body.append("branch_id", clientForm.branch_id);
      const {data} = await api.post<{ok: boolean; proof: string; expires_at: number; income?: MatchedIncome | null}>(
        "/company-clients/registration-payroll-check", body, {timeout: 60000});
      if (sequence !== cdasVerificationSequence.current) return;
      if (!data.ok || !data.proof || !(data.expires_at * 1000 > Date.now())) {
        setCdasVerification({number, status: "invalid", message: "No current CDAS identity confirmation. Please retry."});
        return;
      }
      setCdasVerification({number, status: "verified", nationalId, branch: clientForm.branch_id,
        proof: data.proof, income: data.income, expiresAt: data.expires_at * 1000, message: "Employee number, names and date of birth match CDAS. Confirm the borrower’s identity separately."});
    } catch (error: unknown) {
      if (sequence !== cdasVerificationSequence.current) return;
      const detail = (error as {response?: {data?: {detail?: {code?: string}}}})?.response?.data?.detail;
      const birthMismatch = detail?.code === "PAYSLIP_DOB_MISMATCH";
      const mismatch = birthMismatch || detail?.code === "PAYSLIP_NAME_MISMATCH";
      if (mismatch) changeAttachment("payslip");
      setCdasVerification({number, status: "invalid", message: birthMismatch
        ? "Payslip rejected and removed. The CDAS date of birth differs from the scanned ID. Check both documents."
        : mismatch
        ? "Payslip rejected and removed. The CDAS names differ from those on the scanned ID. Check both documents."
        : getErrorMessage(error, "CDAS verification failed. Please retry.")});
    }
  }

  const clearBorrowerDraft = useCallback(() => {
    setBudgetReview(null);
    setDiscardRequest(null);
    setEditingReview(false);
    setScanPending(false);
    registrationAttempt.current = null;
    setRecovery(null);
    lookupRequest.current?.abort();
    // A discarded draft must not block the next borrower while an old check settles.
    contactRequest.current?.abort();
    contactRequest.current = null;
    setCheckingContacts(false);
    documentRequest.current?.abort();
    documentRequest.current = null;
    setCheckingDocument(false);
    editingIdentity.current = null;
    setScanGeneration(value => value + 1);
    cdasVerificationSequence.current += 1;
    setCdasVerification({number: "", status: "idle", message: null});
    fromPayslip.current = { income: false, employee: false };
    setRegistrationFiles({});
    setIdentityChoice(null);
    setClientForm(emptyClient);
    setExistingLoanCheck(null);
    setExistingLoanCheckStatus("idle");
    setExistingLoanCheckError(null);
    setExistingLoanCheckNonce(value => value + 1);
    setClientStepErrors([]);
  }, []);

  const resetClientDialog = useCallback(() => {
    clearBorrowerDraft();
    setClientStep(0);
  }, [clearBorrowerDraft]);

  function finishDraftExit(nationalId: string | null) {
    resetClientDialog();
    if (nationalId) setClientForm({ ...emptyClient, national_id: nationalId });
    setClientDialog(Boolean(nationalId));
  }

  function requestDraftExit(nextId: string | null) {
    if (submissionPending.current || discardRequest) return;
    // Form updates replace the initial object. Never serialize the draft or files.
    if (clientDialog && (clientForm !== emptyClient || scanPending || documentRequest.current ||
        Object.values(registrationFiles).some(Boolean) || registrationAttempt.current)) {
      setDiscardRequest({scope: scopeKey, nextId});
      return;
    }
    finishDraftExit(nextId);
  }

  function confirmDraftExit() {
    if (!discardRequest || discardRequest.scope !== scopeKey || submissionPending.current) return;
    finishDraftExit(discardRequest.nextId);
  }

  const applyGlobalBorrowerLookup = useEffectEvent((detail: GlobalBorrowerLookupDetail) => {
    const nationalId = detail.nationalId.trim();
    if (nationalId.length < 8) return;

    if (detail.action === "history") {
      setSearch(nationalId);
      setDirectoryInitialSearch(nationalId);
      setDirectoryPage(1);
      setDirectoryOpen(true);
      return;
    }

    requestDraftExit(nationalId);
  });

  useEffect(() => {
    function handleGlobalLookup(event: Event) {
      const detail = (event as CustomEvent<GlobalBorrowerLookupDetail>).detail;
      if (!detail) return;
      applyGlobalBorrowerLookup(detail);
      window.history.replaceState(null, "", window.location.pathname);
    }

    window.addEventListener(GLOBAL_BORROWER_LOOKUP_EVENT, handleGlobalLookup);

    const params = new URLSearchParams(window.location.search);
    const nationalId = params.get("national_id")?.trim() ?? "";
    const requestedAction = params.get("action");
    const action = requestedAction === "new" || requestedAction === "link" || requestedAction === "history"
      ? requestedAction
      : null;
    if (nationalId.length >= 8 && action) {
      const timer = window.setTimeout(() => {
        applyGlobalBorrowerLookup({ action, nationalId });
        window.history.replaceState(null, "", window.location.pathname);
      }, 0);
      return () => {
        window.removeEventListener(GLOBAL_BORROWER_LOOKUP_EVENT, handleGlobalLookup);
        window.clearTimeout(timer);
      };
    }

    return () => window.removeEventListener(GLOBAL_BORROWER_LOOKUP_EVENT, handleGlobalLookup);
  }, []);

  const loadedClientsRef = useRef(false);
  const loadedScopeRef = useRef<string | null>(null);
  const loadSequenceRef = useRef(0);
  const load = useCallback(async (forceRefresh = false) => {
    const sequence = ++loadSequenceRef.current;
    if (loadedScopeRef.current !== scopeKey) {
      if (loadedScopeRef.current !== null) {
        setClientDialog(false);
        resetClientDialog();
      }
      loadedScopeRef.current = scopeKey;
      loadedClientsRef.current = false;
      setLoadedScopeKey(null);
      setClients([]);
      setBranches([]);
      setProducts([]);
      setLoanDialog(false);
      setFeeDialog(false);
      setPortfolioInsights(null);
    }
    pendingDirectory.current?.cancel();
    setDirectoryFailed(false);
    setRefreshing(true);
    if (!loadedClientsRef.current) setLoading(true);

    const directoryTask = (async () => {
      try {
        const request = readClientRegister(scopeKey, forceRefresh);
        pendingDirectory.current = request;
        const rows = await request.result;
        if (sequence !== loadSequenceRef.current) return;
        setClients(rows);
        loadedClientsRef.current = true;
        setLoadedScopeKey(scopeKey);
      } catch (error: unknown) {
        if (sequence === loadSequenceRef.current) {
          setLoadedScopeKey(scopeKey);
          setDirectoryFailed(true);
          toast.error(getErrorMessage(error, "Company clients could not be loaded."));
        }
      } finally {
        if (sequence === loadSequenceRef.current) {
          pendingDirectory.current = null;
          setRefreshing(false);
          setLoading(false);
        }
      }
    })();

    await directoryTask;
  }, [scopeKey, resetClientDialog]);

  useEffect(() => {
    if (!(directoryOpen || clientDialog) || loadedScopeKey !== scopeKey) return;
    let active = true;
    void branchApi.getAll().then(result => {
      if (active) setBranches(result.data.filter(item => item.is_active));
    }).catch(() => {
      if (active) toast.error("Branches could not be loaded.");
    });
    return () => { active = false; };
  }, [directoryOpen, clientDialog, loadedScopeKey, scopeKey]);

  const [loadingMethods, setLoadingMethods] = useState(false);
  useEffect(() => {
    if (!feeDialog || loadedScopeKey !== scopeKey) return;
    let active = true;
    void expenseManagementApi.paymentMethods().then(methods => {
      if (active) setPaymentMethods(methods);
    }).catch(() => {
      if (active) setPaymentMethods(DEFAULT_PAYMENT_METHOD_OPTIONS);
    }).finally(() => {
      if (active) setLoadingMethods(false);
    });
    return () => { active = false; };
  }, [feeDialog, loadedScopeKey, scopeKey]);

  useEffect(() => {
    if (!loading && loadedScopeKey === scopeKey) registerPainted();
  }, [loading, loadedScopeKey, scopeKey]);

  useEffect(() => {
    // Only the expanded directory displays portfolio insights.
    if (!directoryOpen || loadedScopeKey !== scopeKey || !clients.length) return;
    let active = true;
    void getCompanyClientPortfolioInsights(14).then(
      result => { if (active) setPortfolioInsights(result); },
      () => { if (active) setPortfolioInsights(null); },
    );
    return () => { active = false; };
  }, [clients, directoryOpen, loadedScopeKey, scopeKey]);

  useEffect(() => {
    // A microtask avoids background-tab timer throttling and skips discarded mounts.
    if (!activeCompanyId || !activeRole || !currentUserId) return;
    let active = true;
    queueMicrotask(() => { if (active) void load(); });
    return () => {
      active = false;
      loadSequenceRef.current += 1;
      pendingDirectory.current?.cancel();
      pendingDirectory.current = null;
    };
  }, [activeCompanyId, activeRole, currentUserId, load]);

  useEffect(() => {
    const nationalId = String(clientForm.national_id ?? "").trim();
    if (!clientDialog || nationalId.length < 8) {
      setExistingLoanCheck(null);
      setExistingLoanCheckStatus("idle");
      setExistingLoanCheckError(null);
      return;
    }

    const controller = new AbortController();
    lookupRequest.current = controller;
    setExistingLoanCheck(null);
    setExistingLoanCheckStatus("checking");
    setExistingLoanCheckError(null);

    const timer = window.setTimeout(() => {
      void checkCompanyClientExistingLoans(nationalId, controller.signal)
        .then((result) => {
          if (controller.signal.aborted) return;
          if (result.national_id.trim() !== nationalId) {
            throw new Error("The identity check returned a different national ID. Please retry.");
          }
          // Exposure is a read-only lookup, never an editable debt template.
          setExistingLoanCheck(result);
          setExistingLoanCheckStatus("ready");
          if (result.borrower_found) {
            setClientForm(current => current.national_id?.trim() === nationalId
              ? { ...current, temporary_password: null }
              : current);
          }
        })
        .catch((error: unknown) => {
          if (controller.signal.aborted) return;
          setExistingLoanCheck(null);
          setExistingLoanCheckStatus("error");
          setExistingLoanCheckError(
            getErrorMessage(error, "The existing-loan check could not be completed."),
          );
        });
    }, 500);

    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [clientDialog, clientForm.national_id, existingLoanCheckNonce]);

  const selectedProduct = useMemo(
    () => products.find((product) => product.id === loanForm.product_id) ?? null,
    [loanForm.product_id, products],
  );

  useEffect(() => {
    setLoanForm((current) => ({
      ...current,
      installment_due_dates: resizeInstallmentDueDates(current.installment_due_dates, Number(current.term_count || 0)),
    }));
  }, [loanForm.term_count]);

  useEffect(() => {
    let cancelled = false;
    const timer = window.setTimeout(() => {
      const amount = Number(loanForm.requested_amount);
      const months = Number(loanForm.term_count);
      if (!selectedProduct || amount <= 0 || months <= 0 || !installmentDueDatesComplete(loanForm.installment_due_dates, months)) {
        setCalculation(null);
        setCalculating(false);
        return;
      }

      setCalculating(true);
      void calculateLoan({
        principal: amount,
        rate_percent: Number(selectedProduct.interest_rate_percent),
        months,
        processing_fee: Number(selectedProduct.processing_fee),
        interest_method: selectedProduct.interest_method,
        due_dates: loanForm.installment_due_dates,
      })
        .then((result) => {
          if (!cancelled) setCalculation(result);
        })
        .catch((error: unknown) => {
          if (!cancelled) {
            setCalculation(null);
            toast.error(getErrorMessage(error, "The loan calculation could not be completed."));
          }
        })
        .finally(() => {
          if (!cancelled) setCalculating(false);
        });
    }, 300);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [loanForm.installment_due_dates, loanForm.requested_amount, loanForm.term_count, selectedProduct]);

  const employerOptions = useMemo(
    () => Array.from(new Set(clients.map((item) => item.employer_name?.trim()).filter(Boolean) as string[])).sort((a, b) => a.localeCompare(b)),
    [clients],
  );

  const filtered = useMemo(() => {
    const value = search.trim().toLowerCase();
    const bankLast4 = directoryFilters.bankLast4.replace(/\D/g, "").slice(-4);
    const rows = clients.filter((client) => {
      if (value && ![
        client.full_name,
        client.account_reference,
        client.phone,
        client.email,
        client.national_id,
        client.passport_number,
        client.employer_name,
        client.bank_name,
        client.bank_account_last4,
        client.recent_loan_reference,
      ].filter(Boolean).some((item) => String(item).toLowerCase().includes(value))) return false;

      if (directoryFilters.loanStatus !== "all") {
        if (directoryFilters.loanStatus === "none" && client.loan_count !== 0) return false;
        if (directoryFilters.loanStatus !== "none" && !client.loan_statuses.includes(directoryFilters.loanStatus)) return false;
      }
      if (directoryFilters.employmentStatus !== "all" && client.employment_status !== directoryFilters.employmentStatus) return false;
      if (directoryFilters.employer !== "all" && client.employer_name !== directoryFilters.employer) return false;
      if (directoryFilters.branchId !== "all" && client.branch_id !== directoryFilters.branchId) return false;
      if (directoryFilters.openingFeeStatus !== "all" && client.opening_fee_status !== directoryFilters.openingFeeStatus) return false;
      if (!withinWindow(client.next_due_date, directoryFilters.dueWindow)) return false;
      if (!withinWindow(client.next_salary_pay_date, directoryFilters.salaryWindow)) return false;
      if (directoryFilters.bankState === "with" && !client.has_bank_account) return false;
      if (directoryFilters.bankState === "without" && client.has_bank_account) return false;
      if (directoryFilters.loanState === "with" && client.loan_count <= 0) return false;
      if (directoryFilters.loanState === "without" && client.loan_count > 0) return false;
      if (bankLast4 && !String(client.bank_account_last4 ?? "").endsWith(bankLast4)) return false;
      if (directoryFilters.overdueOnly && client.overdue_installment_count <= 0) return false;
      return true;
    });

    if (directoryFilters.groupBy === "employment") {
      return [...rows].sort((a, b) => `${a.employment_status}|${a.full_name}`.localeCompare(`${b.employment_status}|${b.full_name}`));
    }
    if (directoryFilters.groupBy === "employer") {
      return [...rows].sort((a, b) => `${a.employer_name || "~Unemployed / no employer"}|${a.full_name}`.localeCompare(`${b.employer_name || "~Unemployed / no employer"}|${b.full_name}`));
    }
    return rows;
  }, [clients, directoryFilters, search]);

  const activeFilterCount = useMemo(
    () => Object.entries(directoryFilters).filter(([key, value]) => {
      if (key === "groupBy") return value !== "none";
      if (key === "overdueOnly") return value === true;
      if (key === "bankLast4") return Boolean(value);
      return value !== "all";
    }).length,
    [directoryFilters],
  );

  const directoryPageCount = Math.max(1, Math.ceil(filtered.length / directoryPageSize));
  const paginatedClients = useMemo(() => {
    const start = (directoryPage - 1) * directoryPageSize;
    return filtered.slice(start, start + directoryPageSize);
  }, [directoryPage, directoryPageSize, filtered]);
  const directoryRangeStart = filtered.length === 0 ? 0 : ((directoryPage - 1) * directoryPageSize) + 1;
  const directoryRangeEnd = Math.min(directoryPage * directoryPageSize, filtered.length);

  useEffect(() => {
    setDirectoryPage(1);
  }, [directoryFilters, search, directoryPageSize]);

  useEffect(() => {
    setDirectoryPage((current) => Math.min(current, directoryPageCount));
  }, [directoryPageCount]);


  const activeCount = useMemo(
    () => clients.filter((item) => item.status === "active").length,
    [clients],
  );
  const accruedFees = useMemo(
    () => clients
      .filter((item) => item.opening_fee_status !== "paid" && item.opening_fee_status !== "not_required")
      .reduce((sum, item) => sum + Number(item.opening_fee_amount || 0), 0),
    [clients],
  );

  const existingBorrowerFound = existingLoanCheck?.borrower_found === true;
  const borrowerAlreadyLinked = existingLoanCheck?.already_company_client === true;
  const existingLoanFieldsLocked = existingLoanCheckStatus === "checking" || borrowerAlreadyLinked;
  const externalDebtBalanceTotal = existingBorrowerFound
    ? Number(existingLoanCheck?.declared_existing_loan_total ?? 0)
    : activeExternalDebtBalance(clientForm.external_debts);
  const externalDebtMonthlyCommitment = existingBorrowerFound
    ? Number(existingLoanCheck?.external_debt_monthly_commitment ?? 0)
    : monthlyExternalDebtCommitment(clientForm.external_debts);
  const loanHubOutstandingTotal = Number(existingLoanCheck?.loanhub_outstanding_total || 0);
  const hasLoanHubPayments = Boolean(existingLoanCheck?.active_loan_count || loanHubOutstandingTotal > 0);
  const missingInstalments = existingBorrowerFound
    ? (externalDebtBalanceTotal > 0 && externalDebtMonthlyCommitment <= 0)
      || Boolean(existingLoanCheck?.external_debts?.some(row => !["settled", "written_off"].includes(row.status)
        && Number(row.current_balance) > 0 && !(Number(row.monthly_installment) > 0)))
    : clientForm.external_debts.some(row => !["settled", "written_off"].includes(row.status ?? "active")
      && Number(row.current_balance) > 0 && !(Number(row.installment_amount) > 0));
  const combinedExistingExposure = externalDebtBalanceTotal + loanHubOutstandingTotal;
  const hideReviewValues = saving || recoveryLocked || Boolean(discardRequest) || !clientDialog;
  const matchedIncome = cdasVerificationBlocked || !payslipRequired ? undefined : cdasVerification.income;
  const incomeWarning = existingBorrowerFound ? null : incomeDiscrepancy(clientForm.monthly_income, matchedIncome);
  // A new context makes late results and reverted edits ineligible for review.
  // A refreshed CDAS response can have the same expiry but different evidence.
  const budgetContext = useMemo(() => ({
    scopeKey, scanGeneration, payRevision, debtRevision, branch: clientForm.branch_id, income: clientForm.monthly_income,
    status: clientForm.employment_status, sector: clientForm.employment_type, existingBorrowerFound,
    externalDebtMonthlyCommitment, externalDebtBalanceTotal, loanHubOutstandingTotal,
    hasLoanHubPayments, missingInstalments, payslipRequired, cdasVerificationBlocked,
    expiry: cdasVerification.expiresAt, checkedAt: existingLoanCheck?.checked_at,
  }), [scopeKey, scanGeneration, payRevision, debtRevision, clientForm.branch_id, clientForm.monthly_income,
    clientForm.employment_status, clientForm.employment_type, existingBorrowerFound,
    externalDebtMonthlyCommitment, externalDebtBalanceTotal, loanHubOutstandingTotal,
    hasLoanHubPayments, missingInstalments, payslipRequired, cdasVerificationBlocked,
    cdasVerification, existingLoanCheck?.checked_at]);
  // Keep amounts in this draft only. A field edit replaces the estimate until recalculated.
  const activeBudget = budgetReview?.context === budgetContext ? budgetReview : undefined;
  const reviewedBudget = activeBudget?.summary;
  const incomeKey = clientStep === 2 ? "payslip" : "bank_statement";
  const incomeLabel = clientStep === 2 ? "Payslip" : "Bank statement";
  const incomeFile = registrationFiles[incomeKey];
  const activeClientStep = CLIENT_STEPS[clientStep];
  const ActiveClientStepIcon = activeClientStep.icon;
  const clientProgress = ((clientStep + 1) / CLIENT_STEPS.length) * 100;

  function updateDirectoryFilter<K extends keyof DirectoryFilters>(key: K, value: DirectoryFilters[K]) {
    setDirectoryFilters((current) => ({ ...current, [key]: value }));
  }

  function clearDirectoryFilters() {
    setDirectoryFilters(EMPTY_DIRECTORY_FILTERS);
    setSearch("");
    setDirectoryPage(1);
  }

  function showUpcomingPaydayLoans(days = 7) {
    setDirectoryFilters((current) => ({
      ...current,
      bankState: "with",
      loanState: "with",
      salaryWindow: String(days),
    }));
    setDirectoryPage(1);
    setDirectoryOpen(true);
  }

  function updateClient<K extends keyof AssistedCompanyClientCreate>(
    key: K,
    value: AssistedCompanyClientCreate[K],
  ) {
    setClientStepErrors([]);
    if ((key === "first_name" || key === "middle_name" || key === "last_name" || key === "date_of_birth") && clientForm[key] !== value) {
      setBudgetReview(null);
      invalidateCdasVerification();
    }
    if (key === "national_id" || key === "passport_number") {
      const previous = String(clientForm[key] ?? "").trim();
      const next = String(value ?? "").trim();
      if (previous !== next) {
        setBudgetReview(null);
        lookupRequest.current?.abort();
        setExistingLoanCheck(null);
        setExistingLoanCheckError(null);
        setExistingLoanCheckStatus("idle");
        const other = key === "national_id" ? clientForm.passport_number : clientForm.national_id;
        // A first passport can be typed over several keystrokes after Step 1.
        // A later edit of an established identifier starts a clean draft.
        if (other?.trim() || (previous && (editingIdentity.current !== key || !next.startsWith(previous)))) {
          clearBorrowerDraft();
          toast.warning("Identity changed. Re-enter the borrower’s details before continuing.");
        }
        editingIdentity.current = key as "national_id" | "passport_number";
      }
    }
    if (key === "branch_id" && clientForm[key] !== value) {
      clearPayslipValues();
      setRegistrationFiles({});
      setIdentityChoice(null);
    }
    setClientForm((current) => ({ ...current, [key]: value }));
  }

  function updateExternalDebts(debts: CompanyClientExternalDebtInput[]) {
    setDebtRevision(value => value + 1);
    const balance = activeExternalDebtBalance(debts);
    setClientStepErrors([]);
    setClientForm((current) => ({
      ...current,
      external_debts: debts,
      existing_loan_total: balance,
      has_existing_loans: balance > 0 || Number(existingLoanCheck?.active_loan_count || 0) > 0,
    }));
  }

  function validateClientStep(step: ClientStep): RegistrationIssue[] {
    const errors: RegistrationIssue[] = [];
    const report = (target: RegistrationIssue["target"], message: string) => errors.push({ target, message });
    const nationalId = String(clientForm.national_id ?? "").trim();
    const passport = String(clientForm.passport_number ?? "").trim();

    if (step === 0) {
      // Verify an entered national ID before collecting the rest of the profile.
      // Passport-only borrowers continue through the existing identity step.
      if (nationalId && !validDocumentNumber(nationalId, "national_id")) report("national_id", "Enter a national ID with 8–100 letters or digits.");
      if (nationalId && (existingLoanCheckStatus !== "ready" || existingLoanCheck?.national_id.trim() !== nationalId)) {
        report("national_id", existingLoanCheckStatus === "error"
          ? "Retry the national-ID check before continuing."
          : "Wait for the national-ID check to complete before continuing.");
      }
      if (borrowerAlreadyLinked) report("national_id", "This borrower is already linked to the active company.");
      if (!hasLetters(clientForm.first_name)) report("first_name", "Enter the borrower’s first name using letters.");
      if (!hasLetters(clientForm.last_name)) report("last_name", "Enter the borrower’s last name using letters.");
      if (clientForm.middle_name?.trim() && !hasLetters(clientForm.middle_name)) report("middle_name", "Check the middle name.");
      if (!registrationPhoneKey(clientForm.phone)) report("phone", "Enter a borrower phone number with 8 to 15 digits.");
      if (!pastBirthDate(clientForm.date_of_birth)) report("date_of_birth", "Enter a valid date of birth before today.");
      if (!validRegistrationEmail(clientForm.email)) report("email", "Enter a valid email address or leave it blank.");
    }

    if (step === 1) {
      if (!nationalId && !passport) report("national_id", "Enter either a national ID or passport number.");
      if (nationalId && !validDocumentNumber(nationalId, "national_id")) report("national_id", "Enter a national ID with 8–100 letters or digits.");
      if (passport && !validDocumentNumber(passport, "passport")) report("passport_number", "Enter a passport number with 5–100 letters or digits.");
      if (!clientForm.nationality?.trim()) report("nationality", "Enter the borrower’s nationality.");
      else if (!hasLetters(clientForm.nationality)) report("nationality", "Check the nationality.");
      if (!hasLetters(clientForm.district)) report("district", "Enter the borrower’s district.");
      if (existingLoanCheckStatus === "checking") report("national_id", "Wait for the national-ID loan check to finish.");
      if (nationalId && existingLoanCheckStatus === "error") {
        report("national_id", "Retry the national-ID loan check before continuing.");
      }
      if (borrowerAlreadyLinked) report("national_id", "This borrower is already linked to the active company.");
    }

    if (step === 2 && !existingBorrowerFound) {
      errors.push(...incomeIssues(clientForm.employment_status, clientForm.monthly_income, clientForm.income_day));
      if (clientForm.employment_status === "employed" && !clientForm.employment_type) {
        report("employer", "Select whether the borrower works for government, the private sector, an NGO or another employer.");
      }
      if (clientForm.employment_status === "employed" && !clientForm.employer_group_id && !clientForm.new_employer_group) {
        report("employer", "Select the borrower’s employer/work group or add a new group.");
      }
      if (clientForm.employment_status === "self_employed" && !String(clientForm.employment_type ?? "").trim()) {
        report("employer", "Enter the self-employed borrower’s work type or main business activity.");
      }
      for (const message of registrationDebtErrors(clientForm.external_debts)) report("debts", message);
    }

    if (step === 2 && payslipRequired && !registrationFiles.payslip) {
      report("documents", "Attach the government employee’s payslip.");
    } else if (step === 2 && payslipRequired && (cdasVerificationBlocked ||
        !cdasVerification.expiresAt || cdasVerification.expiresAt <= Date.now())) {
      report("documents", "Check the employee number, names and date of birth with CDAS in Step 3 before continuing.");
    }
    if (step === 3 && !existingBorrowerFound) {
      for (const message of registrationBankErrors(clientForm.bank_account)) report("banking", message);
    }

    if (step === 3 && !registrationFiles.bank_statement) {
      report("documents", "Attach the borrower’s bank statement.");
    }
    if (step === 4) {
      const contact = clientForm.next_of_kin;
      if (!hasLetters(contact.name)) report("kin_name", "Enter the full name of the next of kin.");
      if (!hasLetters(contact.relationship)) report("kin_relationship", "Enter their relationship to the borrower.");
      const kinPhone = registrationPhoneKey(contact.phone);
      if (!kinPhone) report("kin_phone", "Enter a next-of-kin phone number with 8 to 15 digits.");
      else if (kinPhone === registrationPhoneKey(clientForm.phone)) report("kin_phone", "Enter a different phone number for the next of kin.");
    }

    if (step === 5) {
      if (!existingBorrowerFound && String(clientForm.temporary_password ?? "").trim().length < 10) {
        report("password", "Create a temporary password with at least 10 characters.");
      }
      if (!existingBorrowerFound) {
        const password = clientForm.temporary_password ?? "";
        if (password !== password.trim() || password.includes("\u0000") || new TextEncoder().encode(password).length > 72) {
          report("password", "Remove outer spaces and null characters and keep the password within 72 bytes.");
        }
        if (!/\p{Lu}/u.test(password) || !/\p{Ll}/u.test(password) || !/\p{Nd}/u.test(password)) {
          report("password", "Use uppercase and lowercase letters and a number.");
        }
        if (password !== confirmPassword.current?.value) report("confirmation", "The temporary passwords must match.");
      }
      if (registrationFiles.identity && !(identityType === "passport" ? passport : nationalId)) {
        report("documents", "Enter the matching document number in Identity and address or remove the identity upload.");
      }
      if (!clientForm.consent_to_credit_checks) {
        report("credit", "Confirm the borrower’s consent to permitted credit checks.");
      }
      if (!clientForm.consent_to_share_profile) {
        report("share", "Confirm the borrower’s consent to share the profile with this company.");
      }
      if (borrowerAlreadyLinked) report(undefined, "This borrower is already linked to the active company.");
    }

    return errors;
  }

  // Browser timers can be delayed while a tab sleeps or a preflight is pending.
  function recheckPayroll() {
    const errors = validateClientStep(2);
    if (!errors.length) return true;
    if (clientStep === LAST_CLIENT_STEP) leaveReview();
    setClientStep(2);
    setClientStepErrors(errors);
    return false;
  }

  function leaveReview() {
    setEditingReview(true);
    // Approval belongs to the details just reviewed, never to a later edit.
    setClientForm(current => ({
      ...current, temporary_password: "", consent_to_credit_checks: false, consent_to_share_profile: false,
    }));
  }

  async function moveToClientStep(target: ClientStep) {
    if (recoveryLocked || submissionPending.current || contactRequest.current || documentRequest.current) return;
    if (target <= clientStep) {
      if (clientStep === LAST_CLIENT_STEP && target < clientStep) leaveReview();
      setClientStepErrors([]);
      setClientStep(target);
      return;
    }

    const returning = editingReview && target === LAST_CLIENT_STEP;
    if (target > clientStep + 1 && !returning) return;
    if (returning && scanPending) {
      setClientStepErrors([{message: "Finish or discard the ID scan before returning to review."}]);
      return;
    }

    // A change can invalidate a different step (e.g. matching borrower and kin phones).
    // Review-only password and consent checks still run on final submission.
    const start = returning || clientStep === 1 ? 0 : clientStep;
    const end = returning ? LAST_CLIENT_STEP : clientStep + 1;
    for (let index = start; index < end; index++) {
      const errors = validateClientStep(index as ClientStep);
      if (errors.length) {
        setClientStep(index as ClientStep);
        setClientStepErrors(errors);
        toast.warning("Complete this step before continuing.", {description: errors[0].message});
        return;
      }
    }

    // Existing links retain their login and contact details. Only new
    // registrations need this preflight. The server checks again on save.
    const passport = returning || clientStep === 1 ? optional(clientForm.passport_number) : null;
    if (!existingBorrowerFound && (returning || clientStep === 0 || passport)) {
      const controller = new AbortController();
      contactRequest.current = controller;
      setCheckingContacts(true);
      try {
        const conflicts = await checkRegistrationContacts({
          phone: clientForm.phone.trim(),
          email: optional(clientForm.email),
          passport_number: passport,
        }, controller.signal);
        if (controller.signal.aborted) return;
        if (conflicts.length) {
          const personal = conflicts.includes("phone") || conflicts.includes("email");
          setClientStep(personal ? 0 : 1);
          const labels = { phone: "Phone number", email: "Email address", passport_number: "Passport number" };
          setClientStepErrors(conflicts.map(field => ({
            message: labels[field] + " already registered. Check the details or look up the existing borrower.",
            target: personal && field === "passport_number" ? undefined : field,
          })));
          return;
        }
      } catch {
        if (!controller.signal.aborted) setClientStepErrors([{message: "Duplicate check unavailable. Try Continue again."}]);
        return;
      } finally {
        if (contactRequest.current === controller) {
          contactRequest.current = null;
          setCheckingContacts(false);
        }
      }
    }

    if (target === LAST_CLIENT_STEP && payslipRequired && !recheckPayroll()) return;
    if (returning) setEditingReview(false);
    setClientStepErrors([]);
    setClientStep(target);
  }

  function nextClientStep() {
    if (clientStep >= LAST_CLIENT_STEP) return;
    moveToClientStep((clientStep + 1) as ClientStep);
  }

  function previousClientStep() {
    if (clientStep <= 0) return;
    void moveToClientStep((clientStep - 1) as ClientStep);
  }

  function updateLoan<K extends keyof InternalClientLoanRequestCreate>(
    key: K,
    value: InternalClientLoanRequestCreate[K],
  ) {
    setLoanForm((current) => {
      if (key === "term_count" && selectedClient) {
        const months = Number(value);
        return { ...current, term_count: months, installment_due_dates: clientPaydaySchedule(selectedClient, months) };
      }
      return { ...current, [key]: value };
    });
  }

  async function reconcileRegistration(requestId: string) {
    setRecovery("checking");
    try {
      const outcome = await checkRegistrationOutcome(requestId);
      if (registrationAttempt.current !== requestId || loadedScopeRef.current !== scopeKey) return;
      if (outcome.status === "completed") {
        forgetSubmission(scopeKey, requestId);
        resetClientDialog();
        setClientDialog(false);
        toast.success("Registration confirmed", { description: "Client reference " + outcome.account_reference });
        void load(true);
      } else {
        setRecovery(outcome.status);
      }
    } catch {
      if (registrationAttempt.current === requestId && loadedScopeRef.current === scopeKey) setRecovery("unknown");
    }
  }

  async function checkLastSubmission() {
    const requestId = registrationAttempt.current;
    if (!requestId || submissionPending.current) return;
    submissionPending.current = true;
    setSaving(true);
    try {
      await reconcileRegistration(requestId);
    } finally {
      submissionPending.current = false;
      setSaving(false);
    }
  }

  async function submitClient(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (recoveryLocked || submissionPending.current || contactRequest.current || documentRequest.current) return;

    if (clientStep < LAST_CLIENT_STEP) {
      nextClientStep();
      return;
    }

    const firstInvalidStep = CLIENT_STEPS.map((_, index) => index as ClientStep).find(
      (step) => validateClientStep(step).length > 0,
    );
    if (firstInvalidStep !== undefined) {
      const errors = validateClientStep(firstInvalidStep);
      if (firstInvalidStep !== LAST_CLIENT_STEP) leaveReview();
      setClientStep(firstInvalidStep);
      setClientStepErrors(errors);
      toast.warning("Review the borrower registration details.", {
        description: errors[0].message,
      });
      return;
    }

    // Do not submit using an earlier lookup for a different ID, even if
    // the user changed identity while the wizard was open.
    const submittedNationalId = String(clientForm.national_id ?? "").trim();
    if (submittedNationalId && (
      existingLoanCheckStatus !== "ready"
      || existingLoanCheck?.national_id.trim() !== submittedNationalId
    )) {
      leaveReview();
      setClientStep(0);
      toast.error("Verify this national ID before submitting the registration.");
      return;
    }
    if (borrowerAlreadyLinked) {
      toast.error("This borrower already belongs to the active company.");
      return;
    }
    submissionPending.current = true;
    setSaving(true);
    let requestId: string | null = null;
    try {
      // Also check the original attached by the Step 1 scanner.
      for (const [key, file] of Object.entries(registrationFiles)) {
        if (!file) continue;
        const error = await registrationFileError(file);
        if (error) {
          const label = key === "identity" ? "ID or passport" : key === "payslip" ? "Payslip" : "Bank statement";
          setClientStepErrors([{target: "documents", message: label + " — " + error}]);
          return;
        }
      }
      const normalizedDebts = (existingBorrowerFound ? [] : clientForm.external_debts).map((debt) => ({
        ...debt,
        creditor: debt.creditor.trim(),
        account_reference: optional(debt.account_reference),
        debt_type: debt.debt_type || "other",
        started_on: optional(debt.started_on),
        original_amount: Number(debt.original_amount || 0),
        current_balance: Number(debt.current_balance || 0),
        installment_amount: Number(debt.installment_amount || 0),
        total_installments: debt.total_installments === null || debt.total_installments === undefined ? null : Number(debt.total_installments),
        installments_paid: Number(debt.installments_paid || 0),
        remaining_installments: debt.remaining_installments === null || debt.remaining_installments === undefined ? null : Number(debt.remaining_installments),
        next_due_date: optional(debt.next_due_date),
        notes: optional(debt.notes),
      }));
      const normalizedBankAccount = !existingBorrowerFound && clientForm.bank_account
        ? {
            ...clientForm.bank_account,
            account_holder: clientForm.bank_account.account_holder.trim(),
            bank_name: clientForm.bank_account.bank_name.trim(),
            branch_name: optional(clientForm.bank_account.branch_name),
            branch_code: optional(clientForm.bank_account.branch_code),
            account_type: String(clientForm.bank_account.account_type || "savings").trim().toLowerCase(),
            currency: String(clientForm.bank_account.currency || "LSL").trim().toUpperCase(),
            account_number: optional(clientForm.bank_account.account_number)?.replace(/[\s/-]+/g, "") ?? null,
            verification_status: "unverified" as const,
            verification_reference: null,
            tokenized_card_provider: null,
            tokenized_card_reference: null,
            masked_card_number: null,
            card_brand: null,
            card_expiry_month: null,
            card_expiry_year: null,
          }
        : null;
      if (loadedScopeRef.current !== scopeKey) return;
      if (payslipRequired && !recheckPayroll()) return;
      requestId = registrationAttempt.current ?? crypto.randomUUID();
      registrationAttempt.current = requestId;
      setRecovery(null);
      rememberSubmission(scopeKey, requestId);
      const created = await openCompanyClientAccount({
        ...clientForm,
        registration_request_id: requestId,
        registration_intent: existingBorrowerFound ? "link" : "new",
        next_of_kin: {
          name: clientForm.next_of_kin.name.trim(),
          relationship: clientForm.next_of_kin.relationship.trim(),
          phone: clientForm.next_of_kin.phone.trim().replace(/[ ()-]/g, ""),
          address: optional(clientForm.next_of_kin.address),
        },
        bank_account: normalizedBankAccount,
        external_debts: normalizedDebts,
        has_existing_loans: normalizedDebts.some((debt) => Number(debt.current_balance || 0) > 0) || Number(existingLoanCheck?.active_loan_count || 0) > 0,
        existing_loan_total: activeExternalDebtBalance(normalizedDebts),
        temporary_password: existingBorrowerFound ? null : optional(clientForm.temporary_password),
        email: optional(clientForm.email),
        middle_name: optional(clientForm.middle_name),
        national_id: optional(clientForm.national_id),
        passport_number: optional(clientForm.passport_number),
        nationality: optional(clientForm.nationality),
        town_or_village: optional(clientForm.town_or_village),
        physical_address: optional(clientForm.physical_address),
        employment_type: optional(clientForm.employment_type),
        payroll_proof: payslipRequired ? cdasVerification.proof : undefined,
        cdas_employee_number: payslipRequired
          ? optional(clientForm.cdas_employee_number)
          : null,
        employer_group_id: clientForm.employment_status === "employed" ? clientForm.employer_group_id : null,
        new_employer_group: clientForm.employment_status === "employed" ? clientForm.new_employer_group : null,
        employer_name: clientForm.employment_status === "employed" ? optional(clientForm.employer_name) : null,
        job_title: ["employed", "self_employed"].includes(clientForm.employment_status) ? optional(clientForm.job_title) : null,
        salary_date: clientForm.income_day ? String(clientForm.income_day) : optional(clientForm.salary_date),
      }, registrationFiles, identityType);
      forgetSubmission(scopeKey, requestId);
      if (registrationAttempt.current !== requestId || loadedScopeRef.current !== scopeKey) return;
      setClients((current) => [created, ...current.filter(row => row.id !== created.id)]);
      resetClientDialog();
      setClientDialog(false);
      toast.success("Borrower account opened", {
        description: created.opening_fee_amount > 0
          ? `${formatMoney(created.opening_fee_amount)} was accrued to the company account.`
          : "The borrower is ready for an internal loan application.",
      });
    } catch (error: unknown) {
      if (registrationAttempt.current !== requestId || loadedScopeRef.current !== scopeKey) return;
      const response = (error as { response?: {status?: number; data?: {detail?: {code?: string}}} })?.response;
      const status = response?.status;
      if (requestId && (!status || status === 408 || status >= 500 ||
          response?.data?.detail?.code === "CHECK_REGISTRATION_STATUS")) {
        // Never replay a registration automatically, including its documents.
        await reconcileRegistration(requestId);
        return;
      }
      if (requestId) forgetSubmission(scopeKey, requestId);
      toast.error(getErrorMessage(error, "The borrower account could not be opened."));
    } finally {
      submissionPending.current = false;
      setSaving(false);
    }
  }


  const [productsLoading, setProductsLoading] = useState(false);
  const [productsFailed, setProductsFailed] = useState(false);

  useEffect(() => {
    if (!loanDialog || !selectedClient || loadedScopeKey !== scopeKey) return;
    let active = true;
    void listLoanProducts().then(rows => {
      if (!active) return;
      const available = rows.filter(item => item.is_active);
      setProducts(available);
      const product = available[0];
      if (product) setLoanForm(current => ({
        ...current,
        product_id: product.id,
        requested_amount: Number(product.min_amount),
        term_count: product.min_term_months ?? 3,
        installment_due_dates: clientPaydaySchedule(selectedClient, product.min_term_months ?? 3),
      }));
    }).catch(() => {
      if (active) setProductsFailed(true);
    }).finally(() => {
      if (active) setProductsLoading(false);
    });
    return () => { active = false; };
  }, [loanDialog, selectedClient, loadedScopeKey, scopeKey]);

  function startInternalLoan(client: CompanyClient) {
    setQuickKin(null);
    setLoanFiles(null);
    setProducts([]);
    setProductsLoading(true);
    setProductsFailed(false);
    setSelectedClient(client);
    setLoanForm({
      ...emptyLoan,
      branch_id: client.branch_id,
      product_id: null,
      requested_amount: 0,
      term_count: 3,
      installment_due_dates: clientPaydaySchedule(client, 3),
    });
    setCalculation(null);
    setLoanDialog(true);
  }

  useEffect(() => {
    if (loading || !clients.length) return;
    const requestedClient = new URLSearchParams(window.location.search).get("request_loan");
    if (!requestedClient) return;
    const matched = clients.find((client) => client.id === requestedClient);
    // Consume the link before opening the modal to avoid reopening it on refresh.
    window.history.replaceState(null, "", window.location.pathname);
    if (!matched) {
      toast.error("Borrower account not found in the active company's clients.");
      return;
    }
    if (matched.status !== "active") {
      toast.error("Only active borrower accounts can request a new loan.");
      return;
    }
    startInternalLoan(matched);
  }, [clients, loading, products]);

  async function submitInternalLoan(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedClient || !selectedProduct || !calculation) return;
    if (!loanFiles || loanFiles.borrowerId !== selectedClient.borrower_id) {
      toast.error("Complete the required loan documents first.");
      return;
    }
    setSaving(true);
    try {
      const created = await createInternalClientLoanRequest(selectedClient.id, {
        ...loanForm,
        documents: loanFiles.documents,
        kin_change: quickKin?.borrower === selectedClient.borrower_id
          ? loanKinChange(quickKin.expected ?? {}, quickKin.edited, quickKin.expected)
          : undefined,
        product_id: selectedProduct.id,
        purpose: optional(loanForm.purpose),
      });
      setLoanDialog(false);
      setSelectedClient(null);
      toast.success("Private loan request created", {
        description: `${created.application_reference} is ready for review and is not broadcast to the marketplace.`,
      });
      router.push(`/company/marketplace?workspace=applications&application=${encodeURIComponent(created.id)}`);
    } catch (error: unknown) {
      toast.error(getErrorMessage(error, "The internal loan request could not be created."));
    } finally {
      setSaving(false);
    }
  }

  function startOpeningFeeSettlement(client: CompanyClient) {
    setFeeClient(client);
    setFeeEvidence(EMPTY_PAYMENT_EVIDENCE);
    setLoadingMethods(true);
    setFeeDialog(true);
  }

  async function submitOpeningFeeSettlement(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!feeClient || loadingMethods) return;
    setSettlingFee(true);
    try {
      if (feeEvidence.payment_method !== "cash" && feeEvidence.payment_method !== "lelefapaygate" && !feeEvidence.proof_reference.trim() && !feeEvidence.proof_url.trim()) {
        toast.warning("Enter a proof reference or proof document location.");
        return;
      }
      const payment = await settleCompanyClientOpeningFee(feeClient.id, {
        payment_method: feeEvidence.payment_method,
        proof_reference: optional(feeEvidence.proof_reference),
        proof_url: optional(feeEvidence.proof_url),
        proof_notes: optional(feeEvidence.proof_notes),
        notes: optional(feeEvidence.proof_notes),
        idempotency_key: `opening-fee-${feeEvidence.payment_method}-${feeClient.id}-${feeClient.opening_fee_amount}`,
      });
      setClients((current) => current.map((item) => item.id === feeClient.id
        ? { ...item, opening_fee_status: "paid", opening_fee_payment_id: payment.id }
        : item));
      setFeeDialog(false);
      setFeeClient(null);
      toast.success("Opening charge settled", {
        description: `${formatMoney(payment.amount, payment.currency)} was recorded through ${paymentMethods.find((item) => item.value === payment.payment_method)?.label ?? titleCase(payment.payment_method)}.`,
      });
    } catch (error: unknown) {
      toast.error(getErrorMessage(error, "The assisted-opening charge could not be settled."));
    } finally {
      setSettlingFee(false);
    }
  }

  function handleCaseEntryCreated(accountId: string, entry: CompanyClientCaseEntry) {
    const closedLegalStatuses = new Set(["completed", "withdrawn", "closed", "resolved"]);
    setClients((current) => current.map((client) => {
      if (client.id !== accountId) return client;
      const legal = entry.entry_type === "legal_action";
      return {
        ...client,
        case_entry_count: client.case_entry_count + 1,
        comment_count: client.comment_count + (legal ? 0 : 1),
        legal_action_count: client.legal_action_count + (legal ? 1 : 0),
        open_legal_action_count: client.open_legal_action_count + (legal && !closedLegalStatuses.has(entry.status) ? 1 : 0),
        latest_case_entry_at: entry.created_at,
        latest_case_entry_kind: entry.entry_type,
      };
    }));
  }

  function handleCaseEntryStatusChanged(accountId: string, previousStatus: string, entry: CompanyClientCaseEntry) {
    const closedLegalStatuses = new Set(["completed", "withdrawn", "closed", "resolved"]);
    const wasOpen = !closedLegalStatuses.has(previousStatus);
    const isOpen = !closedLegalStatuses.has(entry.status);
    if (wasOpen === isOpen) return;
    setClients((current) => current.map((client) => client.id === accountId
      ? { ...client, open_legal_action_count: Math.max(0, client.open_legal_action_count + (isOpen ? 1 : -1)) }
      : client));
  }

  if (loading || loadedScopeKey !== scopeKey) return (
    <div aria-busy="true">
      <div className="flex items-center justify-between gap-3">
        <span role="status">Loading clients…</span>
        <Button variant="outline" onClick={() => void load(true)}>Retry</Button>
      </div>
      <PageLoader rows={7} />
    </div>
  );
  if (directoryFailed && !loadedClientsRef.current) return (
    <div role="alert" className="space-y-3 p-6">
      <p>Could not load the client register. Check your connection and try again.</p>
      <Button onClick={() => void load(true)}>Retry</Button>
    </div>
  );

  return (
    <div className="loanhub-page space-y-6">
      {!clientDialog && currentUserId && activeCompanyId && (
        <RegistrationRecoveryNotice key={scopeKey} scope={scopeKey} onConfirmed={() => void load(true)} />
      )}
      <section className="loanhub-hero flex flex-col justify-between gap-5 p-6 lg:flex-row lg:items-end">
        <div>
          <p className="text-xs font-black uppercase tracking-[0.24em] text-primary">Company client book</p>
          <h1 className="mt-2 text-3xl font-black tracking-tight sm:text-4xl">Borrower accounts and private lending</h1>
          <p className="mt-3 max-w-3xl text-sm leading-6 text-muted-foreground">
            Open verified borrower accounts and submit internal applications that remain private to this lending company.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {directoryFailed && <span role="alert">Refresh failed. Showing the previous list.</span>}
          <Button variant="outline" disabled={refreshing} onClick={() => void load(true)}><RefreshCcw className="h-4 w-4" />{refreshing ? "Refreshing…" : "Refresh"}</Button>
          <Button variant="outline" asChild><Link href="/company/marketplace?workspace=applications"><BookOpenCheck className="h-4 w-4" />Process applications</Link></Button>
          <Button onClick={() => { resetClientDialog(); setClientDialog(true); }}><UserRoundPlus className="h-4 w-4" />Open borrower account</Button>
        </div>
      </section>

      <div className="grid gap-4 md:grid-cols-3">
        <Metric icon={UsersRound} label="Client book" value={String(clients.length)} hint="Borrowers opened by this company" />
        <Metric icon={BookOpenCheck} label="Active accounts" value={String(activeCount)} hint="Ready for internal applications" />
        <Metric icon={CircleDollarSign} label="Opening charges accrued" value={formatMoney(accruedFees)} hint="Company-to-platform opening charge" />
      </div>

      <Card className="overflow-visible rounded-3xl border-border/70 shadow-sm">
        <StickyFilterBar
          ariaLabel="Company client search and filters"
          className="rounded-t-3xl data-[floating=true]:rounded-2xl data-[floating=true]:border"
        >
          <CardHeader className="rounded-[inherit] border-b bg-muted/20">
            <div className="flex flex-col gap-4">
              <div className="flex flex-col justify-between gap-3 lg:flex-row lg:items-center">
                <div>
                  <CardTitle>Company clients</CardTitle>
                  <CardDescription>Search and filter by identity, employment, employer, loan status, due dates, salary pay dates and masked bank-account details.</CardDescription>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button type="button" variant="outline" onClick={() => showUpcomingPaydayLoans(7)}>
                    <Landmark className="h-4 w-4" />Payday + loans
                  </Button>
                  <Button type="button" variant="outline" onClick={() => { setDirectoryPage(1); setDirectoryOpen(true); }}>
                    <Maximize2 className="h-4 w-4" />Open directory
                    {activeFilterCount > 0 ? <Badge variant="secondary">{activeFilterCount}</Badge> : null}
                  </Button>
                </div>
              </div>

              <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-5">
                <SuggestionSearch
                  value={search}
                  onValueChange={setSearch}
                  suggestions={clients.map((client) => ({
                    value: client.full_name || client.account_reference,
                    label: client.full_name || client.account_reference,
                    description: `${client.account_reference} · ${client.phone}`,
                    keywords: [
                      client.user_id,
                      client.borrower_id,
                      client.email ?? "",
                      client.national_id ?? "",
                      client.passport_number ?? "",
                      client.district ?? "",
                      client.employer_name ?? "",
                      client.bank_account_last4 ?? "",
                      client.recent_loan_reference ?? "",
                    ],
                  }))}
                  placeholder="Name, phone, ID, employer, loan ref..."
                  suggestionLabel="Company clients"
                  emptyMessage="No client matches that text."
                  wrapperClassName="md:col-span-2 xl:col-span-2"
                />
                <Select value={directoryFilters.loanStatus} onValueChange={(value) => updateDirectoryFilter("loanStatus", value)}>
                  <SelectTrigger className="w-full"><SelectValue placeholder="Loan status" /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">All loan statuses</SelectItem>
                    <SelectItem value="active">Active loans</SelectItem>
                    <SelectItem value="approved">Approved loans</SelectItem>
                    <SelectItem value="defaulted">Defaulted loans</SelectItem>
                    <SelectItem value="completed">Completed loans</SelectItem>
                    <SelectItem value="pending">Pending loans</SelectItem>
                    <SelectItem value="none">No loan history</SelectItem>
                  </SelectContent>
                </Select>
                <Select value={directoryFilters.employmentStatus} onValueChange={(value) => updateDirectoryFilter("employmentStatus", value)}>
                  <SelectTrigger className="w-full"><SelectValue placeholder="Employment" /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">All employment</SelectItem>
                    <SelectItem value="employed">Employed</SelectItem>
                    <SelectItem value="self_employed">Self employed</SelectItem>
                    <SelectItem value="unemployed">Unemployed</SelectItem>
                    <SelectItem value="student">Student</SelectItem>
                    <SelectItem value="pensioner">Pensioner</SelectItem>
                  </SelectContent>
                </Select>
                <Select value={directoryFilters.dueWindow} onValueChange={(value) => updateDirectoryFilter("dueWindow", value)}>
                  <SelectTrigger className="w-full"><SelectValue placeholder="Next due" /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">Any due date</SelectItem>
                    <SelectItem value="3">Due in 3 days</SelectItem>
                    <SelectItem value="7">Due in 7 days</SelectItem>
                    <SelectItem value="14">Due in 14 days</SelectItem>
                    <SelectItem value="30">Due in 30 days</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
          </CardHeader>
        </StickyFilterBar>
        <CardContent className="overflow-hidden rounded-b-3xl p-0">
          <div className="overflow-x-auto">
            <Table>
              <TableHeader><TableRow><TableHead>Client</TableHead><TableHead>Employment</TableHead><TableHead>Loans</TableHead><TableHead>Next due</TableHead><TableHead>Bank</TableHead><TableHead>Opening charge</TableHead><TableHead className="text-right">Action</TableHead></TableRow></TableHeader>
              <TableBody>
                {filtered.length === 0 ? (
                  <TableRow><TableCell colSpan={7} className="h-40 text-center text-muted-foreground">No company clients match the current filters.</TableCell></TableRow>
                ) : paginatedClients.map((client) => (
                  <TableRow key={client.id}>
                    <TableCell><button type="button" onClick={() => setProfileClient(client)} className="text-left font-black text-primary hover:underline">{client.full_name}</button><p className="text-xs text-muted-foreground">{client.account_reference} · {client.phone}</p></TableCell>
                    <TableCell><p className="font-semibold">{titleCase(client.employment_status)}</p><p className="text-xs text-muted-foreground">{client.employer_name || "No employer recorded"}</p></TableCell>
                    <TableCell><Link prefetch={false} href={`/company/loans?borrower=${encodeURIComponent(client.borrower_id)}`} className="inline-block rounded text-left font-black text-primary underline-offset-4 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary" title={`View all loans for ${client.full_name}`}>{client.loan_count} loan{client.loan_count === 1 ? "" : "s"}<span className="sr-only"> — view loan history for {client.full_name}</span></Link><p className="text-xs text-muted-foreground">{formatMoney(client.outstanding_balance)} outstanding</p></TableCell>
                    <TableCell>
                      <p className="font-semibold">{client.next_due_date ? formatDate(client.next_due_date) : "—"}</p>
                      <p className="text-xs text-muted-foreground">{client.next_due_amount !== null ? formatMoney(client.next_due_amount) : client.overdue_installment_count > 0 ? `${client.overdue_installment_count} overdue` : "No upcoming installment"}</p>
                    </TableCell>
                    <TableCell><p className="font-semibold">{client.bank_name || "No bank"}</p><p className="font-mono text-xs text-muted-foreground">{client.masked_bank_account || "—"}</p></TableCell>
                    <TableCell><p className="font-black">{formatMoney(client.opening_fee_amount, client.opening_fee_currency)}</p><p className="text-xs text-muted-foreground">{titleCase(client.opening_fee_status)}</p></TableCell>
                    <TableCell className="text-right">
                      <div className="flex flex-wrap justify-end gap-2">
                        {client.opening_fee_amount > 0 && client.opening_fee_status !== "paid" ? (
                          <Button size="sm" variant="outline" onClick={() => startOpeningFeeSettlement(client)}><Banknote className="h-4 w-4" />Settle charge</Button>
                        ) : null}
                        <Button size="sm" variant="outline" onClick={() => setProfileClient(client)}><UserRound className="h-4 w-4" />Profile</Button>
                        <Button size="sm" variant="outline" asChild><Link prefetch={false} href={`/company/calls?borrower=${encodeURIComponent(client.borrower_id)}`}><Phone className="h-4 w-4" />Call</Link></Button>
                        <Button size="sm" variant="outline" asChild><Link prefetch={false} href={`/company/documents?client=${client.id}`}><FileText className="h-4 w-4" />Letters</Link></Button>
                        <Button size="sm" variant="outline" asChild disabled={client.status !== "active"}><Link prefetch={false} href={`/company/origination/new?borrower=${client.borrower_id}`}><BookOpenCheck className="h-4 w-4" />Full assessment</Link></Button>
                        <Button size="sm" disabled={client.status !== "active"} onClick={() => startInternalLoan(client)}><Plus className="h-4 w-4" />Quick request</Button>
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          <div className="flex flex-col gap-3 border-t bg-muted/15 px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-xs font-medium text-muted-foreground">
              Showing <span className="font-bold text-foreground">{directoryRangeStart}-{directoryRangeEnd}</span> of{" "}
              <span className="font-bold text-foreground">{filtered.length}</span> clients
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-muted-foreground">Rows</span>
              <Select
                value={String(directoryPageSize)}
                onValueChange={(value) => {
                  setDirectoryPageSize(Number(value));
                  setDirectoryPage(1);
                }}
              >
                <SelectTrigger className="h-8 w-[76px]"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="15">15</SelectItem>
                  <SelectItem value="30">30</SelectItem>
                  <SelectItem value="50">50</SelectItem>
                  <SelectItem value="100">100</SelectItem>
                </SelectContent>
              </Select>
              <Button type="button" size="sm" variant="outline" disabled={directoryPage <= 1} onClick={() => setDirectoryPage((page) => Math.max(1, page - 1))}>
                <ChevronLeft className="h-4 w-4" />Previous
              </Button>
              <Badge variant="outline" className="h-8 px-3">Page {directoryPage} of {directoryPageCount}</Badge>
              <Button type="button" size="sm" variant="outline" disabled={directoryPage >= directoryPageCount} onClick={() => setDirectoryPage((page) => Math.min(directoryPageCount, page + 1))}>
                Next<ChevronRight className="h-4 w-4" />
              </Button>
            </div>
          </div>
        </CardContent>
      </Card>

      <CompanyClientDirectoryWorkspace
        open={directoryOpen}
        onOpenChange={setDirectoryOpen}
        clients={clients}
        branches={branches}
        portfolioInsights={portfolioInsights}
        initialSearch={directoryInitialSearch}
        onStartLoan={startInternalLoan}
        onSettleOpeningFee={startOpeningFeeSettlement}
        onViewProfile={setProfileClient}
        onCaseEntryCreated={handleCaseEntryCreated}
        onCaseEntryStatusChanged={handleCaseEntryStatusChanged}
      />

      <CompanyClientProfileDialog
        open={Boolean(profileClient)}
        client={profileClient}
        onOpenChange={(nextOpen) => { if (!nextOpen) setProfileClient(null); }}
        onStartLoan={startInternalLoan}
      />

      <CustomDialog
        open={clientDialog}
        onOpenChange={(open) => {
          if (!open) requestDraftExit(null);
        }}
        title="Open a borrower account"
        description="A guided six-step registration with automatic national-ID and existing-loan checks."
        banner="/loanhub-horizontal-logo.png"
        bannerAlt="LoanHub assisted borrower registration"
        contentClassName="w-[calc(100%-0.75rem)] max-w-[calc(100%-0.75rem)] sm:w-[85vw] sm:max-w-[85vw]"
        bodyClassName="flex min-h-0 flex-1 flex-col overflow-hidden"
      >
        <form onSubmit={submitClient} className="flex min-h-0 flex-1 flex-col">
          {recovery && (
            <div role="status" className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b bg-amber-50 px-4 py-3 text-sm text-amber-950 dark:bg-amber-950 dark:text-amber-50">
              <p className="min-w-0 flex-1">
                {recovery === "checking" ? "Checking whether the registration was saved…"
                  : recovery === "pending" ? "Still processing. Check again before leaving this tab."
                  : recovery === "not_found" ? "No completed registration found yet. Check again or retry this draft with the same reference."
                  : "Save status unknown. Keep this tab open and check again when connected."}
              </p>
              <Button type="button" size="sm" variant="outline" disabled={saving} onClick={() => void checkLastSubmission()}>
                Check save status
              </Button>
            </div>
          )}
          <div className="shrink-0 border-b bg-gradient-to-r from-primary/5 via-background to-emerald-500/5 px-4 py-4 sm:px-6 lg:px-7">
            <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="outline" className="bg-background/80">
                  <Sparkles className="h-3.5 w-3.5" />
                  Assisted registration
                </Badge>
                {existingLoanCheckStatus === "checking" && (
                  <Badge variant="secondary">
                    <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
                    Checking national ID
                  </Badge>
                )}
                {existingBorrowerFound && (
                  <Badge variant="outline" className="border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300">
                    <UserRound className="h-3.5 w-3.5" />
                    Existing borrower profile
                  </Badge>
                )}
                {borrowerAlreadyLinked && (
                  <Badge variant="destructive">Already linked to this company</Badge>
                )}
              </div>
              <div className="min-w-48 sm:max-w-64 sm:flex-1">
                <div className="mb-1.5 flex items-center justify-between text-[11px] font-bold text-muted-foreground">
                  <span>Step {clientStep + 1} of {CLIENT_STEPS.length}</span>
                  <span>{Math.round(clientProgress)}%</span>
                </div>
                <Progress value={clientProgress} className="h-2" />
              </div>
            </div>
          </div>

          <div className="grid min-h-0 flex-1 lg:grid-cols-[250px_minmax(0,1fr)]">
            <aside className="hidden min-h-0 overflow-y-auto border-r bg-muted/15 p-4 lg:flex lg:flex-col">
              <div className="space-y-2">
                {CLIENT_STEPS.map((step, index) => {
                  const Icon = step.icon;
                  const completed = index < clientStep;
                  const active = index === clientStep;
                  const available = index <= clientStep + 1;
                  return (
                    <button
                      key={step.title}
                      type="button"
                      disabled={!available || saving || checkingContacts || recoveryLocked}
                      onClick={() => moveToClientStep(index as ClientStep)}
                      className={`group flex w-full items-start gap-3 rounded-2xl border px-3 py-3 text-left transition ${
                        active
                          ? "border-primary/40 bg-primary/10 shadow-sm"
                          : completed
                            ? "border-emerald-500/25 bg-emerald-500/5 hover:bg-emerald-500/10"
                            : "border-transparent hover:border-border hover:bg-background"
                      } ${!available ? "cursor-not-allowed opacity-45" : ""}`}
                    >
                      <span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl ${
                        active
                          ? "bg-primary text-primary-foreground"
                          : completed
                            ? "bg-emerald-600 text-white"
                            : "bg-muted text-muted-foreground group-hover:text-foreground"
                      }`}>
                        {completed ? <Check className="h-4 w-4" /> : <Icon className="h-4 w-4" />}
                      </span>
                      <span className="min-w-0 pt-0.5">
                        <span className="block text-xs font-black uppercase tracking-wide text-muted-foreground">
                          Step {index + 1}
                        </span>
                        <span className="mt-0.5 block text-sm font-bold">{step.shortTitle}</span>
                        <span className="mt-1 block text-[11px] leading-4 text-muted-foreground">
                          {step.description}
                        </span>
                      </span>
                    </button>
                  );
                })}
              </div>

              <div className="mt-auto rounded-2xl border bg-background/80 p-4">
                <p className="text-[11px] font-black uppercase tracking-[0.14em] text-muted-foreground">
                  Registration summary
                </p>
                <div className="mt-3 space-y-2 text-xs">
                  <SummaryLine label="Borrower" value={[clientForm.first_name, clientForm.last_name].filter(Boolean).join(" ") || "Not entered"} />
                  <SummaryLine label="Identity" value={maskedIdentifier(clientForm.national_id) || maskedIdentifier(clientForm.passport_number) || "Not entered"} />
                  <SummaryLine label="Income" value={clientForm.monthly_income !== null ? formatMoney(clientForm.monthly_income) : "Not supplied"} />
                  <SummaryLine label="Banking" value={clientForm.bank_account ? (clientForm.bank_account.bank_name || "Details in progress") : "Not supplied"} />
                  <SummaryLine label="Existing exposure" value={formatMoney(combinedExistingExposure)} />
                </div>
              </div>
            </aside>

            <div className="flex min-h-0 min-w-0 flex-col">
              <div className="shrink-0 border-b bg-muted/10 px-4 py-3 lg:hidden">
                <div className="flex items-center gap-3">
                  <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl bg-primary text-primary-foreground">
                    <ActiveClientStepIcon className="h-5 w-5" />
                  </div>
                  <div className="min-w-0">
                    <p className="text-[11px] font-black uppercase tracking-wider text-muted-foreground">
                      Step {clientStep + 1} of {CLIENT_STEPS.length}
                    </p>
                    <p className="truncate font-black">{activeClientStep.title}</p>
                    <p className="truncate text-xs text-muted-foreground">{activeClientStep.description}</p>
                  </div>
                </div>
              </div>

              <ScrollArea key={clientStep} className="min-h-0 flex-1">
                <div className="space-y-6 p-4 sm:p-6 lg:p-8">
                  {clientStepErrors.length > 0 && <RegistrationErrors issues={clientStepErrors} />}

                  {clientStep === 0 && (
                    <FormSection
                      icon={ContactRound}
                      title="Personal and contact details"
                      description="Finish in this tab. Other tabs and devices do not share this draft. Set the password for a new login in Step 6."
                    >
                      <div className="space-y-3">
                        <RegistrationIdScan
                          onPendingChange={setScanPending}
                          key={`${scanGeneration}-${clientForm.national_id ?? ""}`}
                          currentId={clientForm.national_id ?? ""}
                          attached={identityType === "national_id" ? registrationFiles.identity : undefined}
                          onApply={(details, file) => {
                            if (clientForm.national_id?.trim() !== details.national_id.trim()) {
                              clearBorrowerDraft();
                            } else invalidateCdasVerification();
                            setClientStepErrors([]);
                            setClientForm(current => ({ ...current, ...details }));
                            setIdentityChoice("national_id");
                            setRegistrationFiles(current => ({ ...current, identity: file }));
                          }}
                        />
                        <Field label="Check national ID first" description="Enter the national ID before capturing personal details. LoanHub checks existing borrower and loan records automatically.">
                          <div className="relative">
                            <Input data-registration-target="national_id" aria-label="National ID" className="h-11 pr-10" autoFocus autoComplete="off" value={clientForm.national_id ?? ""} aria-describedby="national-id-first-check" onBlur={() => { editingIdentity.current = null; }} onChange={(event) => updateClient("national_id", event.target.value)} />
                            {existingLoanCheckStatus === "checking" ? <LoaderCircle className="absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 animate-spin text-primary" /> : existingLoanCheckStatus === "ready" ? <CircleCheckBig className="absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 text-emerald-600" /> : null}
                          </div>
                        </Field>
                        <ExistingLoanCheckPanel
                          id="national-id-first-check"
                          status={existingLoanCheckStatus}
                          result={existingLoanCheck}
                          error={existingLoanCheckError}
                          onRetry={() => setExistingLoanCheckNonce((value) => value + 1)}
                        />
                        <p className="text-xs text-muted-foreground">Borrowers without a national ID can continue using a passport in the next step.</p>
                      </div>
                      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
                        <Field label="First name" required>
                          <Input data-registration-target="first_name" aria-label="First name" className="h-11" required autoFocus autoComplete="given-name" value={clientForm.first_name} onChange={(event) => updateClient("first_name", event.target.value)} />
                        </Field>
                        <Field label="Middle name">
                          <Input data-registration-target="middle_name" aria-label="Middle name" className="h-11" autoComplete="additional-name" value={clientForm.middle_name ?? ""} onChange={(event) => updateClient("middle_name", event.target.value)} />
                        </Field>
                        <Field label="Last name" required>
                          <Input data-registration-target="last_name" aria-label="Last name" className="h-11" required autoComplete="family-name" value={clientForm.last_name} onChange={(event) => updateClient("last_name", event.target.value)} />
                        </Field>
                        <Field label="Phone" required description="Use a number the borrower can access for authentication and notices.">
                          <Input data-registration-target="phone" aria-label="Phone" className="h-11" required inputMode="tel" autoComplete="tel" value={clientForm.phone} onChange={(event) => updateClient("phone", event.target.value)} />
                        </Field>
                        <Field label="Email" description="Optional, but recommended for statements and account recovery.">
                          <Input data-registration-target="email" aria-label="Email" className="h-11" type="email" autoComplete="email" value={clientForm.email ?? ""} onChange={(event) => updateClient("email", event.target.value)} />
                        </Field>
                        <Field label="Date of birth" required>
                          <Input data-registration-target="date_of_birth" aria-label="Date of birth" className="h-11" required type="date" value={clientForm.date_of_birth} onChange={(event) => updateClient("date_of_birth", event.target.value)} />
                        </Field>
                        <Field label="Gender" required>
                          <Select value={clientForm.gender} onValueChange={(value) => updateClient("gender", value as AssistedCompanyClientCreate["gender"])}>
                            <SelectTrigger className="h-11 w-full"><SelectValue /></SelectTrigger>
                            <SelectContent>
                              <SelectItem value="male">Male</SelectItem>
                              <SelectItem value="female">Female</SelectItem>
                              <SelectItem value="other">Other</SelectItem>
                            </SelectContent>
                          </Select>
                        </Field>
                        <Field label="Marital status">
                          <Select value={clientForm.marital_status ?? "none"} onValueChange={(value) => updateClient("marital_status", value === "none" ? null : value as AssistedCompanyClientCreate["marital_status"])}>
                            <SelectTrigger className="h-11 w-full"><SelectValue /></SelectTrigger>
                            <SelectContent>
                              <SelectItem value="none">Not supplied</SelectItem>
                              <SelectItem value="single">Single</SelectItem>
                              <SelectItem value="married">Married</SelectItem>
                              <SelectItem value="divorced">Divorced</SelectItem>
                              <SelectItem value="widowed">Widowed</SelectItem>
                            </SelectContent>
                          </Select>
                        </Field>
                      </div>
                    </FormSection>
                  )}

                  {clientStep === 1 && (
                    <FormSection
                      icon={IdCard}
                      title="Identity and residence"
                      description="LoanHub verifies the identity and automatically checks current borrower and loan records."
                    >
                      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
                        <Field label="National ID" description="The automatic loan check starts after 8 characters.">
                          <div className="relative">
                            <Input data-registration-target="national_id" aria-label="National ID" className="h-11 pr-10" autoFocus value={clientForm.national_id ?? ""} autoComplete="off" aria-describedby="national-id-loan-check" onBlur={() => { editingIdentity.current = null; }} onChange={(event) => updateClient("national_id", event.target.value)} />
                            {existingLoanCheckStatus === "checking" ? <LoaderCircle className="absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 animate-spin text-primary" /> : existingLoanCheckStatus === "ready" ? <CircleCheckBig className="absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 text-emerald-600" /> : null}
                          </div>
                        </Field>
                        <Field label="Passport number" description="Use this when the borrower has no national ID.">
                          <Input data-registration-target="passport_number" aria-label="Passport number" className="h-11" value={clientForm.passport_number ?? ""} onBlur={() => { editingIdentity.current = null; }} onChange={(event) => updateClient("passport_number", event.target.value)} />
                        </Field>
                        <Field label="Nationality" required description="Check the nationality against the borrower’s ID or passport and correct it if needed.">
                          <Input data-registration-target="nationality" aria-label="Nationality" className="h-11" required maxLength={100} value={clientForm.nationality ?? ""} onChange={(event) => updateClient("nationality", event.target.value)} />
                        </Field>
                        <Field label="Branch">
                          <Select value={clientForm.branch_id ?? "none"} onValueChange={(value) => updateClient("branch_id", value === "none" ? null : value)}>
                            <SelectTrigger className="h-11 w-full"><SelectValue /></SelectTrigger>
                            <SelectContent>
                              <SelectItem value="none">Use active staff branch</SelectItem>
                              {branches.map((branch) => <SelectItem key={branch.id} value={branch.id}>{branch.name}</SelectItem>)}
                            </SelectContent>
                          </Select>
                        </Field>
                        <Field label="District" required>
                          <Input data-registration-target="district" aria-label="District" className="h-11" required value={clientForm.district} onChange={(event) => updateClient("district", event.target.value)} />
                        </Field>
                        <Field label="Town or village">
                          <Input className="h-11" value={clientForm.town_or_village ?? ""} onChange={(event) => updateClient("town_or_village", event.target.value)} />
                        </Field>
                        <Field label="Physical address">
                          <Textarea aria-label="Borrower physical address" className="min-h-24 resize-y" rows={3} maxLength={500} value={clientForm.physical_address ?? ""} onChange={(event) => updateClient("physical_address", event.target.value)} />
                        </Field>
                      </div>

                      <ExistingLoanCheckPanel
                        id="national-id-loan-check"
                        status={existingLoanCheckStatus}
                        result={existingLoanCheck}
                        error={existingLoanCheckError}
                        onRetry={() => setExistingLoanCheckNonce((value) => value + 1)}
                      />
                    </FormSection>
                  )}

                  {existingBorrowerFound && (clientStep === 2 || clientStep === 3) && (
                    <Alert>
                      <ShieldCheck className="h-4 w-4" />
                      <AlertTitle>{clientStep === 2 ? "Employment and debt history" : "Existing bank accounts"}</AlertTitle>
                      <AlertDescription>
                        {clientStep === 2
                          ? `Employment and payroll will stay unchanged. Current total exposure is ${formatMoney(combinedExistingExposure)}. No debts will be copied.`
                          : "Linking keeps the existing bank accounts and verification status. Continue to record next of kin for this company."}
                      </AlertDescription>
                    </Alert>
                  )}

                  {clientStep === 2 && !existingBorrowerFound && (
                    <FormSection
                      icon={BriefcaseBusiness}
                      title="Employment and affordability"
                      description="Record the borrower’s current work, income and declared or detected loan exposure."
                    >
                      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
                        <Field label="Employment status" required>
                          <Select value={clientForm.employment_status} onValueChange={(value) => {
                            const employmentStatus = value as AssistedCompanyClientCreate["employment_status"];
                            setClientStepErrors([]);
                            clearPayslipValues();
                            setClientForm((current) => ({
                              ...current,
                              employment_status: employmentStatus,
                              employment_type: null,
                              cdas_employee_number: null,
                              employer_group_id: null,
                              employer_name: null,
                              new_employer_group: null,
                              job_title: ["employed", "self_employed"].includes(employmentStatus) ? current.job_title : null,
                            }));
                          }}>
                            <SelectTrigger className="h-11 w-full"><SelectValue /></SelectTrigger>
                            <SelectContent>
                              {["employed", "self_employed", "unemployed", "student", "pensioner"].map((value) => <SelectItem key={value} value={value}>{titleCase(value)}</SelectItem>)}
                            </SelectContent>
                          </Select>
                        </Field>
                        <div className="md:col-span-2" data-registration-target="employer" role="group" aria-label="Employment details" tabIndex={-1}>
                          <EmployerGroupRegistrationField
                            employmentStatus={clientForm.employment_status}
                            employmentType={clientForm.employment_type}
                            cdasEmployeeNumber={clientForm.cdas_employee_number}
                            employerGroupId={clientForm.employer_group_id}
                            employerName={clientForm.employer_name}
                            newEmployerGroup={clientForm.new_employer_group}
                            required={clientForm.employment_status === "employed"}
                            onChange={(selection) => {
                              setClientStepErrors([]);
                              if ("employment_type" in selection && selection.employment_type !== clientForm.employment_type) {
                                clearPayslipValues();
                              } else if ("cdas_employee_number" in selection) {
                                if (selection.cdas_employee_number !== clientForm.cdas_employee_number) fromPayslip.current.employee = false;
                                invalidateCdasVerification();
                              }
                              setClientForm((current) => ({ ...current, ...selection }));
                            }}
                          />
                        </div>
                        {["employed", "self_employed"].includes(clientForm.employment_status) ? (
                          <Field label={clientForm.employment_status === "self_employed" ? "Role / trade" : "Job title"}>
                            <Input className="h-11" value={clientForm.job_title ?? ""} onChange={(event) => updateClient("job_title", event.target.value)} />
                          </Field>
                        ) : null}
                        <Field label="Monthly income" required={needsRegularIncome(clientForm.employment_status)} description="Gross monthly income declared by the borrower.">
                          <Input data-registration-target="monthly_income" aria-label="Monthly income" className="h-11" type="number" min={0} step="0.01" inputMode="decimal" value={clientForm.monthly_income ?? ""} onChange={(event) => editMonthlyIncome(event.target.value ? Number(event.target.value) : null)} />
                        </Field>
                        <Field label="Income / pay day" required={needsRegularIncome(clientForm.employment_status)} description="Day of the month the borrower normally receives income, for example 20 for the 20th.">
                          <Input data-registration-target="income_day" aria-label="Income day" className="h-11" type="number" min={1} max={31} inputMode="numeric" value={clientForm.income_day ?? ""} onChange={(event) => updateClient("income_day", event.target.value ? Number(event.target.value) : null)} placeholder="1–31" />
                        </Field>
                      </div>

                      <div data-registration-target="debts" role="group" aria-label="Existing debts" tabIndex={-1}>
                        <ExternalDebtRegistrationFields
                          debts={clientForm.external_debts}
                          onChange={updateExternalDebts}
                          disabled={existingLoanFieldsLocked}
                        />
                      </div>

                      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                        <ReviewMetric label="Open LoanHub loans" value={String(existingLoanCheck?.active_loan_count ?? 0)} />
                        <ReviewMetric label="LoanHub outstanding" value={formatMoney(loanHubOutstandingTotal)} />
                        <ReviewMetric label="External monthly commitment" value={formatMoney(externalDebtMonthlyCommitment)} />
                        <ReviewMetric label="Total existing exposure" value={formatMoney(combinedExistingExposure)} />
                      </div>
                    </FormSection>
                  )}

                  {clientStep === 3 && !existingBorrowerFound && (
                    <FormSection
                      icon={Landmark}
                      title="Banking details"
                      description="Capture the borrower’s bank account for salary, payout and repayment workflows. A bank statement is required even if account details are entered later."
                    >
                      <div data-registration-target="banking" role="group" aria-label="Banking details" tabIndex={-1}>
                        <ClientBankingRegistrationStep
                          value={clientForm.bank_account}
                          borrowerName={[clientForm.first_name, clientForm.middle_name, clientForm.last_name].filter(Boolean).join(" ")}
                          onChange={(value) => updateClient("bank_account", value)}
                        />
                      </div>
                    </FormSection>
                  )}

                  {(clientStep === 2 || clientStep === 3) && (
                    <fieldset data-registration-target="documents" tabIndex={-1} disabled={saving || checkingDocument || recoveryLocked}
                      className="space-y-3 rounded-xl border bg-muted/20 p-4">
                      <legend className="px-2 text-sm font-semibold">
                        {clientStep === 2 ? (payslipRequired ? "Government payslip · Required" : "Payslip · Optional") : "Bank statement · Required"}
                      </legend>
                      <p className="text-sm text-muted-foreground">{clientStep === 2 && payslipRequired ? "Attach one payslip page for this employee only." : "Attach only this borrower’s document."} PDF, JPG or PNG up to 25 MB. Saved confidentially when registration succeeds.</p>
                      <div className="flex flex-wrap items-center gap-3">
                        <label className="cursor-pointer rounded-lg border border-primary/50 p-3 text-sm font-semibold text-primary focus-within:ring-2">
                          {incomeFile ? "Replace" : "Choose"} {incomeLabel}
                          <input type="file" className="sr-only" accept=".jpg,.jpeg,.png,.pdf" onChange={event => {
                            const file = event.currentTarget.files?.[0];
                            event.currentTarget.value = "";
                            if (file) void selectAttachment(incomeKey, file, incomeLabel);
                          }} />
                        </label>
                        {checkingDocument && <span role="status">Checking file…</span>}
                        {incomeFile && <>
                          <RegistrationPrivateValue label={incomeLabel + " file name"} value={incomeFile.name} filename locked={hideReviewValues} />
                          <Button type="button" variant="ghost" onClick={() => changeAttachment(incomeKey)}>Remove</Button>
                        </>}
                      </div>
                      {clientStep === 2 && payslipRequired && <div className="space-y-2">
                        {existingBorrowerFound && <Field label="Employee number for payslip verification" required>
                          <Input value={governmentEmployeeNumber} onChange={event => {
                            fromPayslip.current.employee = false;
                            invalidateCdasVerification();
                            updateClient("cdas_employee_number", event.target.value);
                          }} />
                        </Field>}
                        {(!registrationFiles.identity || identityType !== "national_id") &&
                          <p role="alert">Return to Step 1 and scan the borrower’s national ID.</p>}
                        <Button type="button" variant="outline" disabled={cdasVerification.status === "checking" || !governmentEmployeeNumber
                          || !registrationFiles.identity || identityType !== "national_id" || !registrationFiles.payslip}
                          onClick={() => void verifyPayroll()}>
                          {cdasVerification.status === "checking" ? "Checking CDAS…" : "Check employee number, names and birth date with CDAS"}
                        </Button>
                        {cdasVerification.message && <p role={cdasVerification.status === "invalid" ? "alert" : "status"}>{cdasVerification.message}</p>}
                      </div>}
                      {clientStep === 2 && <RegistrationIncome
                        key={[payRevision, clientForm.employment_status, clientForm.employment_type, externalDebtMonthlyCommitment,
                          externalDebtBalanceTotal, loanHubOutstandingTotal, existingLoanCheck?.checked_at,
                          cdasVerification.expiresAt, cdasVerificationBlocked, existingBorrowerFound, hasLoanHubPayments, missingInstalments].join("-")}
                        budget={reviewedBudget} inputs={activeBudget?.inputs}
                        setBudget={(inputs, summary) => setBudgetReview({context: budgetContext, inputs, summary})}
                        matched={matchedIncome} incomeWarning={incomeWarning}
                        hasLoanHubPayments={hasLoanHubPayments} missingInstalments={missingInstalments}
                        trackerError={existingBorrowerFound ? undefined : registrationTrackerError(clientForm.external_debts)}
                        commitment={externalDebtMonthlyCommitment} file={registrationFiles.payslip} government={payslipRequired}
                        verified={!cdasVerificationBlocked} payrollExpiresAt={cdasVerification.expiresAt} checking={cdasVerification.status === "checking"}
                        employee={governmentEmployeeNumber} applyGross={existingBorrowerFound ? undefined : applyPayslipIncome}
                        verify={applyPayslipEmployee} />}
                    </fieldset>
                  )}

                  {clientStep === 4 && (
                    <FormSection
                      icon={UsersRound}
                      title="Next of kin"
                      description="Ask the borrower who to contact if you cannot reach them. This contact is not a guarantor."
                    >
                      <div className="grid gap-4 md:grid-cols-2">
                        <Field label="Full name" required>
                          <Input data-registration-target="kin_name" className="h-11" aria-label="Next of kin full name" autoComplete="off" required maxLength={200}
                            value={clientForm.next_of_kin.name} placeholder="First name and surname"
                            onChange={(event) => updateClient("next_of_kin", { ...clientForm.next_of_kin, name: event.target.value })} />
                        </Field>
                        <Field label="Relationship to borrower" required>
                          <Input data-registration-target="kin_relationship" className="h-11" aria-label="Relationship to borrower" autoComplete="off" required maxLength={100}
                            value={clientForm.next_of_kin.relationship} placeholder="e.g. Sister, father or spouse"
                            onChange={(event) => updateClient("next_of_kin", { ...clientForm.next_of_kin, relationship: event.target.value })} />
                        </Field>
                        <Field label="Phone number" required description="Enter a local number or include the country code.">
                          <Input data-registration-target="kin_phone" className="h-11" type="tel" aria-label="Next of kin phone number" autoComplete="off" required maxLength={30}
                            value={clientForm.next_of_kin.phone} placeholder="+266 5XXX XXXX"
                            onChange={(event) => updateClient("next_of_kin", { ...clientForm.next_of_kin, phone: event.target.value })} />
                        </Field>
                        <Field label="Physical address (optional)">
                          <Textarea aria-label="Next of kin physical address" autoComplete="off" maxLength={500} rows={3}
                            value={clientForm.next_of_kin.address ?? ""} placeholder="Village or street, town and district"
                            onChange={(event) => updateClient("next_of_kin", { ...clientForm.next_of_kin, address: event.target.value })} />
                        </Field>
                      </div>
                    </FormSection>
                  )}

                  {clientStep === 5 && (
                    <div className="space-y-5">
                      <FormSection
                        icon={ClipboardCheck}
                        title="Review borrower information"
                        description={existingBorrowerFound
                          ? "Check the entered details against the borrower. Linking keeps the existing login and shared profile. Only company-specific details are added."
                          : "Check each section with the borrower. Going back clears consent and the temporary password."}
                      >
                        <div className="grid gap-4 md:grid-cols-2">
                          <ReviewCard icon={UserRound} title="Borrower" onEdit={saving ? undefined : () => void moveToClientStep(0)}>
                            <ReviewItem label="Full name" value={[clientForm.first_name, clientForm.middle_name, clientForm.last_name].filter(Boolean).join(" ") || "Not supplied"} />
                            <ReviewItem label="Phone" value={clientForm.phone || "Not supplied"} />
                            <ReviewItem label="Email" value={clientForm.email || "Not supplied"} />
                            <ReviewItem label="Gender" value={titleCase(clientForm.gender)} />
                            <ReviewItem label="Marital status" value={clientForm.marital_status ? titleCase(clientForm.marital_status) : "Not supplied"} />
                            <ReviewItem label="Date of birth" value={clientForm.date_of_birth ? formatDate(clientForm.date_of_birth) : "Not supplied"} />
                          </ReviewCard>
                          <ReviewCard icon={MapPin} title="Identity and residence" onEdit={saving ? undefined : () => void moveToClientStep(1)}>
                            <ReviewItem label="National ID" value={
                              <RegistrationPrivateValue label="National ID" value={clientForm.national_id} locked={hideReviewValues} />
                            } />
                            <ReviewItem label="Passport" value={
                              <RegistrationPrivateValue label="Passport" value={clientForm.passport_number} locked={hideReviewValues} />
                            } />
                            <ReviewItem label="Nationality" value={optional(clientForm.nationality) || "Not supplied"} />
                            <ReviewItem label="District" value={clientForm.district || "Not supplied"} />
                            <ReviewItem label="Address" value={[clientForm.town_or_village, clientForm.physical_address].filter(Boolean).join(", ") || "Not supplied"} />
                          </ReviewCard>
                          <ReviewCard icon={UsersRound} title="Next of kin" onEdit={saving ? undefined : () => void moveToClientStep(4)}>
                            <ReviewItem label="Full name" value={clientForm.next_of_kin.name} />
                            <ReviewItem label="Relationship" value={clientForm.next_of_kin.relationship} />
                            <ReviewItem label="Phone" value={clientForm.next_of_kin.phone} />
                            <ReviewItem label="Address" value={clientForm.next_of_kin.address || "Not supplied"} />
                          </ReviewCard>
                          <ReviewCard icon={BriefcaseBusiness} title="Employment and affordability" onEdit={saving || existingBorrowerFound ? undefined : () => void moveToClientStep(2)}>
                            {existingBorrowerFound ? (
                              <ReviewItem label="Employment and payroll" value="Existing details retained" />
                            ) : <>
                            <ReviewItem label="Employment" value={titleCase(clientForm.employment_status)} />
                            {clientForm.employment_status === "employed" ? (
                              <>
                                <ReviewItem label="Employment type" value={clientForm.employment_type ? titleCase(clientForm.employment_type) : "Not supplied"} />
                                <ReviewItem label="Employer / work group" value={clientForm.new_employer_group ? `${clientForm.new_employer_group.code} — ${clientForm.new_employer_group.name}` : (clientForm.employer_name || "Not supplied")} />
                                {clientForm.employment_type === "government" ? <ReviewItem label="Employee No." value={clientForm.cdas_employee_number
                                  ? <RegistrationPrivateValue label="employee number" value={clientForm.cdas_employee_number} locked={hideReviewValues} />
                                  : "Not supplied — CDAS cannot be enabled yet"} /> : null}
                              </>
                            ) : clientForm.employment_status === "self_employed" ? (
                              <ReviewItem label="Work type" value={clientForm.employment_type || "Not supplied"} />
                            ) : null}
                            {["employed", "self_employed"].includes(clientForm.employment_status) ? <ReviewItem label="Job / role" value={clientForm.job_title || "Not supplied"} /> : null}
                            <ReviewItem label="Income / pay day" value={clientForm.income_day ? `Day ${clientForm.income_day} of each month` : "Not supplied"} />
                            <ReviewItem label="Monthly income" value={clientForm.monthly_income !== null ? formatMoney(clientForm.monthly_income) : "Not supplied"} />
                            {!hideReviewValues && incomeWarning && <p role="status" className="col-span-full font-medium text-amber-800 dark:text-amber-300">{incomeWarning}</p>}
                            <ReviewItem label="External loans" value={clientForm.external_debts.length > 0 ? `${clientForm.external_debts.length} tracked · ${formatMoney(externalDebtBalanceTotal)}` : "None recorded"} />
                            </>}
                            <ReviewItem label="LoanHub balance" value={formatMoney(loanHubOutstandingTotal)} />
                            {!existingBorrowerFound && clientForm.external_debts.map((debt, index) => (
                              <details key={index} className="rounded-lg border p-3 text-sm">
                                <summary className="cursor-pointer font-medium">{debt.creditor} · {formatMoney(debt.current_balance)}</summary>
                                <div className="mt-2 space-y-2">
                                  <ReviewItem label="Start date" value={debt.started_on ? formatDate(debt.started_on) : "Not supplied"} />
                                  <ReviewItem label="Original amount" value={formatMoney(debt.original_amount)} />
                                  <ReviewItem label="Instalment" value={formatMoney(debt.installment_amount) + " · " + titleCase(debt.installment_frequency)} />
                                  <ReviewItem label="Remaining" value={String(debt.remaining_installments ?? "Not supplied")} />
                                  <ReviewItem label="Next due" value={debt.next_due_date ? formatDate(debt.next_due_date) : "Not supplied"} />
                                  <ReviewItem label="Status" value={titleCase(debt.status ?? "active")} />
                                </div>
                              </details>
                            ))}
                            <ReviewItem label="External instalments" value={formatMoney(externalDebtMonthlyCommitment)} />
                            <ReviewItem label="Total exposure" value={formatMoney(combinedExistingExposure)} />
                          </ReviewCard>
                          <ReviewCard icon={BriefcaseBusiness} title="Monthly affordability" onEdit={saving ? undefined : () => void moveToClientStep(2)}>
                            {hideReviewValues ? <p>Estimate hidden</p> : reviewedBudget ? <>
                              <ReviewItem label="Income source" value={reviewedBudget.source === "matched_payslip" ? "Matched payslip" : "Manually entered"} />
                              <ReviewItem label="All loan payments" value={formatMoney(Number(reviewedBudget.monthly_commitments))} />
                              {reviewedBudget.payroll_debt != null && <ReviewItem label="Via payroll" value={formatMoney(Number(reviewedBudget.payroll_debt))} />}
                              <ReviewItem label="Outside payroll" value={formatMoney(Number(reviewedBudget.outside_payroll))} />
                              <ReviewItem label="Allowances and buffer" value={formatMoney(Number(reviewedBudget.allowances))} />
                              <ReviewItem label="Disposable income" value={formatMoney(Number(reviewedBudget.disposable))} />
                              <ReviewItem label="Required minimum" value={formatMoney(Number(reviewedBudget.minimum_remaining))} />
                              <ReviewItem label="Estimated limit" value={formatMoney(Number(reviewedBudget.estimate))} />
                              {budgetExplanation(reviewedBudget) && <ReviewItem label="What sets the limit" value={budgetExplanation(reviewedBudget)} />}
                              <ReviewItem label="After instalment" value={formatMoney(Number(reviewedBudget.remaining))} />
                              <p className="text-xs text-muted-foreground">Indicative only. This estimate does not approve a loan or update the borrower’s profile.</p>
                            </> : <p className="text-sm text-muted-foreground">No current estimate. Use Step 3 to calculate monthly capacity.</p>}
                          </ReviewCard>
                          <ReviewCard icon={Landmark} title="Banking" onEdit={saving || existingBorrowerFound ? undefined : () => void moveToClientStep(3)}>
                            {existingBorrowerFound ? (
                              <ReviewItem label="Bank accounts" value="Existing details retained" />
                            ) : <>
                            <ReviewItem label="Bank" value={clientForm.bank_account?.bank_name || "Not supplied"} />
                            <ReviewItem label="Account holder" value={clientForm.bank_account?.account_holder || "Not supplied"} />
                            <ReviewItem label="Account" value={clientForm.bank_account?.account_number ? `••••${String(clientForm.bank_account.account_number).replace(/[\s/-]+/g, "").slice(-4)}` : "Not supplied"} />
                            <ReviewItem label="Account type" value={clientForm.bank_account ? titleCase(clientForm.bank_account.account_type || "savings") : "Not supplied"} />
                            <ReviewItem label="Currency" value={clientForm.bank_account?.currency || "Not supplied"} />
                            <ReviewItem label="Salary account" value={clientForm.bank_account ? (clientForm.bank_account.salary_account ? "Yes" : "No") : "Not supplied"} />
                            </>}
                          </ReviewCard>
                          <ReviewCard icon={BadgeCheck} title="Account outcome" onEdit={saving ? undefined : () => void moveToClientStep(1)}>
                            <ReviewItem label="Registration" value={existingBorrowerFound ? "Link existing LoanHub borrower" : "Create a new borrower account"} />
                            <ReviewItem label="Consent" value={clientForm.consent_to_credit_checks && clientForm.consent_to_share_profile ? "Both confirmed" : "Confirmation required"} />
                            <ReviewItem label="Login" value={existingBorrowerFound ? "Existing login retained" : "Password change required at first sign-in"} />
                            <ReviewItem label="Branch" value={branches.find((branch) => branch.id === clientForm.branch_id)?.name || "Active staff branch"} />
                            <ReviewItem label="Loan check" value={existingLoanCheckStatus === "ready" ? "Completed" : clientForm.national_id ? titleCase(existingLoanCheckStatus) : "Not applicable"} />
                          </ReviewCard>
                        </div>
                      </FormSection>

                      <FormSection
                        icon={FileText}
                        title="Supporting documents"
                        description="PDF, JPG or PNG up to 25 MB each. Saved as confidential files under Client profile → Documents when you open the account."
                      >
                        <p className="text-sm text-muted-foreground" role="status">
                          {checkingDocument ? "Checking file…" : `${Object.values(registrationFiles).filter(Boolean).length} of 3 files attached`}.
                          {" "}Changing files clears both consents.
                        </p>
                        <fieldset data-registration-target="documents" aria-label="Supporting documents" tabIndex={-1} disabled={saving || checkingDocument || recoveryLocked} className="grid gap-4 lg:grid-cols-3">
                          {(["identity", "payslip", "bank_statement"] as const).map((key) => {
                            const label = { identity: "ID or passport", payslip: "Payslip", bank_statement: "Bank statement" }[key];
                            const file = registrationFiles[key];
                            return (
                              <div key={key} className="flex min-w-0 flex-col gap-3 rounded-xl border bg-muted/20 p-4">
                                <p className="text-sm font-bold">{label} · {key === "bank_statement" || (key === "payslip" && payslipRequired) ? "Required" : "Optional"}</p>
                                {key === "identity" && (
                                  <Select value={identityType} disabled={saving || checkingDocument || recoveryLocked} onValueChange={(choice) => {
                                    setIdentityChoice(choice === "passport" ? "passport" : "national_id");
                                    changeAttachment("identity");
                                  }}>
                                    <SelectTrigger aria-label="Identity document type"><SelectValue /></SelectTrigger>
                                    <SelectContent>
                                      <SelectItem value="national_id">National ID</SelectItem>
                                      <SelectItem value="passport">Passport</SelectItem>
                                    </SelectContent>
                                  </Select>
                                )}
                                {file && (
                                  <div className="flex items-center gap-2 text-sm">
                                    <span className="min-w-0 flex-1 break-all">
                                      <RegistrationPrivateValue label={label + " file name"} value={file.name} filename locked={hideReviewValues} />
                                      {" · "}{Math.ceil(file.size / 1024)} KB
                                    </span>
                                    <Button type="button" size="sm" variant="ghost" aria-label={`Remove ${label}`}
                                      onClick={() => {
                                        changeAttachment(key);
                                      }}>Remove</Button>
                                  </div>
                                )}
                                <label className="mt-auto cursor-pointer rounded-lg border border-dashed border-primary/50 bg-background p-3 text-center text-sm font-semibold text-primary hover:bg-primary/5 focus-within:ring-2 focus-within:ring-primary">
                                  {file ? "Replace" : "Choose file"}
                                  <input className="sr-only" type="file" aria-label={`Upload ${label}`}
                                    accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png"
                                    onChange={(event) => {
                                      const selected = event.currentTarget.files?.[0];
                                      event.currentTarget.value = "";
                                      if (selected) void selectAttachment(key, selected, label);
                                    }} />
                                </label>
                              </div>
                            );
                          })}
                        </fieldset>
                      </FormSection>

                      <FormSection
                        icon={LockKeyhole}
                        title="Login access"
                        description="Check the login details before opening the account."
                      >
                          <Field
                            label={existingBorrowerFound ? "Existing login account" : "Temporary password"}
                            required={!existingBorrowerFound}
                            description={existingBorrowerFound ? "The existing LoanHub login will be linked; no replacement password is created." : "Use at least 10 characters with uppercase and lowercase letters and a number. The borrower must change it at first sign-in."}
                          >
                            <div className="relative">
                              <LockKeyhole className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                              <Input data-registration-target="password" aria-label="Temporary password" readOnly={saving || recoveryLocked} maxLength={72} className="h-11 pl-9" required={!existingBorrowerFound} disabled={existingBorrowerFound} type="password" minLength={10} autoComplete="new-password" value={clientForm.temporary_password ?? ""} placeholder={existingBorrowerFound ? "Existing account will be linked" : "At least 10 characters"} onChange={(event) => updateClient("temporary_password", event.target.value)} />
                            </div>
                          </Field>
                          {!existingBorrowerFound && (
                            <Field label="Confirm temporary password" required>
                              <Input data-registration-target="confirmation" aria-label="Confirm temporary password" ref={confirmPassword} className="h-11" type="password" required minLength={10} maxLength={72}
                                autoComplete="new-password" readOnly={saving || recoveryLocked} onChange={() => setClientStepErrors([])} />
                            </Field>
                          )}
                      </FormSection>

                      <FormSection
                        icon={ShieldCheck}
                        title="Borrower declarations and consent"
                        description="Read each declaration to the borrower and record consent before submission."
                      >
                        <div className="grid gap-3 lg:grid-cols-3">
                          <ConsentChoice
                            disabled
                            label="Borrower has existing loans"
                            description="Derived automatically from LoanHub loans and tracked external obligations."
                            checked={combinedExistingExposure > 0}
                            onCheckedChange={() => undefined}
                          />
                          <ConsentChoice
                            disabled={saving || recoveryLocked}
                            target="credit"
                            label="Consent to credit checks"
                            description="Authorises affordability and permitted credit-information checks."
                            checked={clientForm.consent_to_credit_checks}
                            onCheckedChange={(value) => updateClient("consent_to_credit_checks", value)}
                          />
                          <ConsentChoice
                            disabled={saving || recoveryLocked}
                            target="share"
                            label="Consent to share profile"
                            description="Allows this company to use the borrower profile for lending workflows."
                            checked={clientForm.consent_to_share_profile}
                            onCheckedChange={(value) => updateClient("consent_to_share_profile", value)}
                          />
                        </div>
                      </FormSection>
                    </div>
                  )}
                </div>
              </ScrollArea>
            </div>
          </div>

          <Separator />
          <div className="flex shrink-0 flex-col gap-3 border-t border-border/60 bg-background/95 px-4 py-4 shadow-[0_-10px_30px_-24px_rgba(0,0,0,0.35)] backdrop-blur sm:px-6 lg:flex-row lg:items-center lg:justify-between lg:px-7">
            <div className="min-w-0">
              <p className="text-sm font-bold">{activeClientStep.title}</p>
              <p className="text-xs leading-5 text-muted-foreground">
                {clientStep === LAST_CLIENT_STEP
                  ? "Confirm consent and submit the assisted borrower registration."
                  : editingReview
                    ? "Return to review checks all steps. Confirm consent again before submitting."
                    : "Complete the required fields, then continue to the next step."}
              </p>
            </div>
            <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
              <Button type="button" variant="ghost" onClick={() => requestDraftExit(null)} disabled={saving}>
                Cancel
              </Button>
              {clientStep > 0 && (
                <Button type="button" variant="outline" onClick={previousClientStep} disabled={saving || checkingContacts || recoveryLocked}>
                  <ChevronLeft className="h-4 w-4" />
                  Back
                </Button>
              )}
              {editingReview && clientStep < LAST_CLIENT_STEP - 1 && (
                <Button type="button" variant="outline" onClick={() => void moveToClientStep(LAST_CLIENT_STEP as ClientStep)}
                  disabled={saving || checkingContacts || recoveryLocked || borrowerAlreadyLinked || existingLoanCheckStatus === "checking"}>
                  Return to review
                </Button>
              )}
              {clientStep < LAST_CLIENT_STEP ? (
                <Button type="button" onClick={nextClientStep} disabled={saving || checkingContacts || borrowerAlreadyLinked || existingLoanCheckStatus === "checking" || (clientStep === 2 && cdasVerificationBlocked)}>
                  {checkingContacts ? "Checking details…" : editingReview && clientStep === LAST_CLIENT_STEP - 1 ? "Return to review" : "Continue"}
                  <ChevronRight className="h-4 w-4" />
                </Button>
              ) : (
                <LoadingButton type="submit" loading={saving} loadingText="Opening account…" disabled={recoveryLocked || checkingDocument || borrowerAlreadyLinked || existingLoanCheckStatus === "checking"}>
                  <BadgeCheck className="h-4 w-4" />
                  {recovery === "not_found" ? "Retry save" : existingBorrowerFound ? "Link borrower account" : "Open borrower account"}
                </LoadingButton>
              )}
            </div>
          </div>
        </form>
      </CustomDialog>

      <CustomDialog
        open={feeDialog}
        onOpenChange={(open) => {
          if (settlingFee) return;
          setFeeDialog(open);
          if (!open) setFeeClient(null);
        }}
        title="Settle assisted-opening charge"
        description={feeClient ? `Record how the company paid the opening charge for ${feeClient.full_name}.` : "Record the company payment settlement."}
        contentClassName="sm:max-w-lg"
      >
        <form onSubmit={submitOpeningFeeSettlement} className="space-y-5 p-6 sm:p-8">
          <div className="rounded-3xl border border-primary/20 bg-gradient-to-br from-primary/10 via-card to-emerald-500/10 p-5">
            <p className="text-xs font-black uppercase tracking-[0.18em] text-muted-foreground">Amount due</p>
            <p className="mt-2 text-3xl font-black">{formatMoney(feeClient?.opening_fee_amount ?? 0, feeClient?.opening_fee_currency ?? "LSL")}</p>
            <p className="mt-2 text-sm text-muted-foreground">Company money out → platform owner money in</p>
          </div>
          {loadingMethods ? <p role="status">Loading payment methods…</p> : <PaymentMethodFields methods={paymentMethods} value={feeEvidence} onChange={setFeeEvidence} />}
          <DialogFooter className="mx-0 mb-0"><Button type="button" variant="outline" onClick={() => setFeeDialog(false)} disabled={settlingFee}>Cancel</Button><LoadingButton type="submit" disabled={loadingMethods} loading={settlingFee} loadingText="Recording payment…"><Banknote className="h-4 w-4" />Confirm payment</LoadingButton></DialogFooter>
        </form>
      </CustomDialog>

      <AlertDialog open={clientDialog && discardRequest?.scope === scopeKey}
        onOpenChange={open => { if (!open) setDiscardRequest(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {discardRequest?.nextId ? "Switch borrowers and discard this draft?" : "Discard this registration draft?"}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {recovery
                ? "Closing the draft cannot cancel a submitted request. Check the client register before registering again."
                : "The details and attachments in this draft will be cleared. No registration will be submitted."}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel type="button">Keep editing</AlertDialogCancel>
            <AlertDialogAction type="button" variant="destructive" disabled={saving} onClick={confirmDraftExit}>
              {discardRequest?.nextId ? "Discard and switch" : "Discard draft"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <CustomDialog
        open={loanDialog}
        onOpenChange={(open) => !saving && setLoanDialog(open)}
        title={`Private loan request${selectedClient ? ` — ${selectedClient.full_name}` : ""}`}
        description="This application stays inside the active company and moves directly to the internal application processing queue."
        contentClassName="sm:max-w-3xl"
      >
        <form onSubmit={submitInternalLoan} className="space-y-6 p-6 sm:p-8">
          {productsLoading ? (
            <p role="status">Loading loan products…</p>
          ) : productsFailed ? (
            <p role="alert">Loan products could not be loaded. Close and reopen Quick request to retry.</p>
          ) : products.length === 0 ? (
            <div className="rounded-3xl border border-amber-500/30 bg-amber-500/10 p-5">
              <p className="font-black">A loan product is required</p>
              <p className="mt-1 text-sm text-muted-foreground">A company owner or administrator must create an active product before this request can be submitted.</p>
              <Button asChild variant="outline" className="mt-4"><Link href="/company/products"><PackagePlus className="h-4 w-4" />Open loan products</Link></Button>
            </div>
          ) : (
            <>
              {loanDialog && selectedClient && (
                <LoanKinSummary saving={saving} onEdit={setQuickKin} key={selectedClient.id} borrowerId={selectedClient.borrower_id} />
              )}
              {loanDialog && selectedClient && (
                <NewLoanDocumentPanel key={selectedClient.borrower_id} borrowerId={selectedClient.borrower_id} disabled={saving} onChange={setLoanFiles} />
              )}
              <Field label="Loan product"><Select value={loanForm.product_id ?? "none"} onValueChange={(value) => {
                const product = products.find((item) => item.id === value) ?? null;
                setLoanForm((current) => ({
                  ...current,
                  product_id: product?.id ?? null,
                  requested_amount: product
                    ? Math.min(
                        Math.max(current.requested_amount || Number(product.min_amount), Number(product.min_amount)),
                        Number(product.max_amount),
                      )
                    : current.requested_amount,
                  term_count: product ? Math.min(Math.max(current.term_count, product.min_term_months), product.max_term_months) : current.term_count,
                  installment_due_dates: selectedClient ? clientPaydaySchedule(selectedClient, product ? Math.min(Math.max(current.term_count, product.min_term_months), product.max_term_months) : current.term_count) : current.installment_due_dates,
                }));
              }}><SelectTrigger><SelectValue placeholder="Select a loan product" /></SelectTrigger><SelectContent>{products.map((product) => <SelectItem key={product.id} value={product.id}>{product.name} · {Number(product.interest_rate_percent)}%</SelectItem>)}</SelectContent></Select></Field>
              {selectedProduct ? <p className="-mt-3 text-xs text-muted-foreground">Allowed amount {formatMoney(selectedProduct.min_amount)}–{formatMoney(selectedProduct.max_amount)} · {selectedProduct.min_term_months}–{selectedProduct.max_term_months} months</p> : null}
              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Requested amount"><Input required type="number" min={selectedProduct ? Number(selectedProduct.min_amount) : 1} max={selectedProduct ? Number(selectedProduct.max_amount) : undefined} step="0.01" value={loanForm.requested_amount || ""} onChange={(event) => updateLoan("requested_amount", Number(event.target.value || 0))} /></Field>
                <Field label="Months"><Input required type="number" min={selectedProduct?.min_term_months ?? 1} max={selectedProduct?.max_term_months ?? 120} value={loanForm.term_count} onChange={(event) => updateLoan("term_count", Number(event.target.value || 1))} /></Field>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-muted/20 p-3 text-sm">
                <div>
                  <p className="font-semibold">Payday-based repayment dates</p>
                  <p className="text-muted-foreground">LoanHub pre-fills monthly installments from the borrower&apos;s next salary pay date{selectedClient?.next_salary_pay_date ? ` (${selectedClient.next_salary_pay_date})` : selectedClient?.income_day ? ` (day ${selectedClient.income_day})` : ""}. You can still edit each date manually.</p>
                </div>
                <Button type="button" variant="outline" disabled={!selectedClient} onClick={() => selectedClient && updateLoan("installment_due_dates", clientPaydaySchedule(selectedClient, loanForm.term_count))}>Reset to pay dates</Button>
              </div>
              <InstallmentDueDateFields
                description="Dates automatically follow the borrower's salary pay day. Adjust any installment date manually when the actual pay date differs."
                count={Number(loanForm.term_count || 0)}
                value={loanForm.installment_due_dates}
                onChange={(dates) => updateLoan("installment_due_dates", dates)}
              />
              <Field label="Purpose"><Textarea value={loanForm.purpose ?? ""} onChange={(event) => updateLoan("purpose", optional(event.target.value))} placeholder="What the borrower needs the loan for" /></Field>
              <MicroLoanPreview calculation={calculation} calculating={calculating} />
            </>
          )}
          <DialogFooter className="mx-0 mb-0"><Button type="button" variant="outline" onClick={() => setLoanDialog(false)} disabled={saving}>Cancel</Button><LoadingButton type="submit" loading={saving} loadingText="Creating request…" disabled={!selectedProduct || !calculation || calculating || !loanFiles || loanFiles.borrowerId !== selectedClient?.borrower_id}>Create and process request</LoadingButton></DialogFooter>
        </form>
      </CustomDialog>
    </div>
  );
}

function Field({
  label,
  children,
  description,
  required = false,
}: {
  label: string;
  children: ReactNode;
  description?: string;
  required?: boolean;
}) {
  return (
    <div className="group rounded-2xl border border-border/50 bg-muted/[0.22] p-3.5 transition-all duration-200 hover:border-border/80 hover:bg-muted/30 focus-within:border-primary/30 focus-within:bg-background focus-within:shadow-sm">
      <div className="mb-2.5 space-y-1">
        <Label className="text-xs font-black tracking-[0.01em] text-foreground/90">
          {label}{required ? <span className="ml-1 text-destructive">*</span> : null}
        </Label>
        {description ? <p className="text-[11px] leading-4 text-muted-foreground/90">{description}</p> : null}
      </div>
      {children}
    </div>
  );
}

type QuickKin = { borrower: string; expected: ClientNextOfKin | null; edited: Record<string, string> };

function LoanKinSummary({ borrowerId, saving, onEdit }: {
  borrowerId: string;
  saving: boolean;
  onEdit: (value: QuickKin | null) => void;
}) {
  const [contact, setContact] = useState<ClientNextOfKin | null>();
  const [failed, setFailed] = useState(false);
  const [draft, setDraft] = useState<Record<string, string> | null>(null);
  useEffect(() => {
    let active = true;
    void getLoanNextOfKin(borrowerId).then(
      (value) => { if (active) setContact(value); },
      () => { if (active) setFailed(true); },
    );
    return () => { active = false; };
  }, [borrowerId]);

  return (
    <ReviewCard icon={UsersRound} title="Next of kin · Client profile">
      {contact === undefined ? (
        <p role="status">{failed ? "Could not load next of kin. Check the client profile." : "Loading next of kin…"}</p>
      ) : (
        <fieldset disabled={saving} className="grid gap-3 sm:col-span-2 sm:grid-cols-2">
          {(["name", "relationship", "phone", "address"] as const).map((key, index) => (
            <Field key={key} label={["Full name", "Relationship", "Phone", "Physical address (optional)"][index]}>
              <Input type={key === "phone" ? "tel" : "text"} autoComplete="off"
                maxLength={[200, 100, 30, 500][index]} value={(draft ?? contact)?.[key] ?? ""}
                onChange={(event) => {
                  const edited = { ...(draft ?? loanNextOfKin(contact)), [key]: event.target.value };
                  setDraft(edited);
                  onEdit({ borrower: borrowerId, expected: contact, edited });
                }} />
            </Field>
          ))}
          <p className="text-sm text-muted-foreground sm:col-span-2">Creating this request saves next-of-kin changes to the client profile. Include a full name, relationship and phone.</p>
          {draft && <Button type="button" variant="outline" onClick={() => { setDraft(null); onEdit(null); }}>Discard contact edits</Button>}
        </fieldset>
      )}
    </ReviewCard>
  );
}

function FormSection({
  icon: Icon,
  title,
  description,
  children,
}: {
  icon: typeof UserRound;
  title: string;
  description: string;
  children: ReactNode;
}) {
  return (
    <Card className="overflow-hidden rounded-[28px] border border-border/60 bg-card/95 shadow-sm shadow-black/5">
      <CardHeader className="border-b border-border/60 bg-gradient-to-r from-primary/[0.08] via-background to-emerald-500/[0.05] px-5 py-5 sm:px-6">
        <div className="flex items-start gap-3.5">
          <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl border border-primary/15 bg-primary/10 text-primary shadow-sm">
            <Icon className="h-5 w-5" />
          </div>
          <div className="min-w-0">
            <CardTitle className="text-base font-black tracking-tight">{title}</CardTitle>
            <CardDescription className="mt-1 max-w-3xl text-xs leading-5 sm:text-sm">{description}</CardDescription>
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-5 bg-gradient-to-b from-background to-muted/10 p-4 sm:p-6">{children}</CardContent>
    </Card>
  );
}

function ConsentChoice({
  target,
  label,
  description,
  checked,
  disabled = false,
  onCheckedChange,
}: {
  label: string;
  description: string;
  checked: boolean;
  disabled?: boolean;
  target?: "credit" | "share";
  onCheckedChange: (value: boolean) => void;
}) {
  return (
    <label className={`group flex min-h-24 items-start gap-3 rounded-2xl border p-4 transition ${disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer hover:border-primary/50 hover:bg-primary/5"} ${checked ? "border-primary/40 bg-primary/5" : "bg-background"}`}>
      <Checkbox data-registration-target={target} className="mt-0.5" checked={checked} disabled={disabled} onCheckedChange={(value) => onCheckedChange(value === true)} />
      <span className="min-w-0">
        <span className="block text-sm font-bold">{label}</span>
        <span className="mt-1 block text-xs leading-5 text-muted-foreground">{description}</span>
      </span>
    </label>
  );
}

function SummaryLine({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-start justify-between gap-3">
      <span className="text-muted-foreground">{label}</span>
      <span className="max-w-[130px] truncate text-right font-semibold" title={value}>{value}</span>
    </div>
  );
}

function ReviewMetric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-2xl border bg-muted/20 p-4">
      <p className="text-[11px] font-black uppercase tracking-wide text-muted-foreground">{label}</p>
      <p className="mt-1 text-lg font-black">{value}</p>
    </div>
  );
}

function ReviewCard({
  onEdit,
  icon: Icon,
  title,
  children,
}: {
  onEdit?: () => void;
  icon: typeof UserRound;
  title: string;
  children: ReactNode;
}) {
  return (
    <Card className="overflow-hidden rounded-2xl border-border/70 shadow-none">
      <CardHeader className="border-b bg-muted/20 px-4 py-3">
        <CardTitle className="flex items-center gap-2 text-sm">
          <Icon className="h-4 w-4 text-primary" />
          {title}
          {onEdit && <Button type="button" variant="ghost" size="sm" className="ml-auto h-7" aria-label={`Edit ${title}`} onClick={onEdit}>Edit</Button>}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 p-4">{children}</CardContent>
    </Card>
  );
}

function ReviewItem({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="grid grid-cols-[110px_minmax(0,1fr)] gap-3 text-sm">
      <span className="text-muted-foreground">{label}</span>
      <span className="min-w-0 break-words font-semibold">{value}</span>
    </div>
  );
}

function ExistingLoanCheckPanel({
  id,
  status,
  result,
  error,
  onRetry,
}: {
  id: string;
  status: "idle" | "checking" | "ready" | "error";
  result: CompanyClientExistingLoanCheck | null;
  error: string | null;
  onRetry?: () => void;
}) {
  if (status === "idle") {
    return <p id={id} className="text-xs text-muted-foreground">Enter at least 8 national-ID characters to check existing LoanHub loans automatically. External credit-bureau information still requires borrower consent.</p>;
  }

  if (status === "checking") {
    return <div id={id} role="status" className="flex items-center gap-3 rounded-2xl border border-primary/20 bg-primary/5 p-4 text-sm"><LoaderCircle className="h-5 w-5 animate-spin text-primary" /><div><p className="font-bold">Checking existing loans…</p><p className="text-xs text-muted-foreground">Searching LoanHub borrower and outstanding-loan records.</p></div></div>;
  }

  if (status === "error") {
    return (
      <div id={id} role="alert" className="flex flex-col gap-3 rounded-2xl border border-destructive/30 bg-destructive/5 p-4 text-sm sm:flex-row sm:items-start">
        <TriangleAlert className="mt-0.5 h-5 w-5 shrink-0 text-destructive" />
        <div className="min-w-0 flex-1">
          <p className="font-bold text-destructive">Existing-loan check failed</p>
          <p className="mt-1 text-xs text-muted-foreground">{error}</p>
        </div>
        {onRetry ? (
          <Button type="button" size="sm" variant="outline" onClick={onRetry}>
            <RefreshCcw className="h-3.5 w-3.5" />
            Retry
          </Button>
        ) : null}
      </div>
    );
  }

  if (!result?.borrower_found && (result?.legacy_capture_count ?? 0) > 0) {
    return <div id={id} role="status" className="rounded-2xl border border-amber-500/30 bg-amber-500/5 p-4 text-sm"><p className="font-bold">Historical cash-out records found</p><p className="mt-1 text-xs text-muted-foreground">{result!.legacy_capture_count} legacy cash-out capture(s) match this national ID in your company. Review the legacy register before creating a new account. These captures may not yet be posted as live loans.</p></div>;
  }

  if (!result?.borrower_found) {
    return <div id={id} role="status" className="flex items-start gap-3 rounded-2xl border border-emerald-500/30 bg-emerald-500/5 p-4 text-sm"><ShieldCheck className="mt-0.5 h-5 w-5 text-emerald-600" /><div><p className="font-bold">No existing LoanHub borrower record found</p><p className="text-xs text-muted-foreground">The loan fields remain editable so staff can record debts declared from outside LoanHub.</p></div></div>;
  }

  return (
    <div id={id} role="status" className={`rounded-2xl border p-4 ${result.already_company_client ? "border-destructive/30 bg-destructive/5" : result.has_existing_loans ? "border-amber-500/30 bg-amber-500/5" : "border-emerald-500/30 bg-emerald-500/5"}`}>
      <div className="flex items-start gap-3">
        <ShieldCheck className={`mt-0.5 h-5 w-5 ${result.already_company_client ? "text-destructive" : result.has_existing_loans ? "text-amber-600" : "text-emerald-600"}`} />
        <div className="min-w-0 flex-1">
          <p className="font-bold">{result.already_company_client ? "Borrower already belongs to this company" : result.has_existing_loans ? "Existing loan exposure detected" : "Existing borrower found with no outstanding loan"}</p>
          <p className="mt-1 text-xs text-muted-foreground">{result.already_company_client ? "Open the existing client record instead of creating another company account." : "Confirm the surname, date of birth, registered phone and consent. Linking preserves the existing profile."}</p>
        </div>
      </div>
      {result.legacy_capture_count > 0 ? <p className="mt-3 text-xs font-semibold text-amber-700">{result.legacy_capture_count} historical cash-out capture(s) also match this ID in your company. Review the legacy register to avoid duplicates.</p> : null}
      <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-xl border bg-background/70 p-3"><p className="text-[11px] font-black uppercase tracking-wide text-muted-foreground">Open LoanHub loans</p><p className="mt-1 text-lg font-black">{result.active_loan_count}</p></div>
        <div className="rounded-xl border bg-background/70 p-3"><p className="text-[11px] font-black uppercase tracking-wide text-muted-foreground">LoanHub outstanding</p><p className="mt-1 text-lg font-black">{formatMoney(result.loanhub_outstanding_total)}</p></div>
        <div className="rounded-xl border bg-background/70 p-3"><p className="text-[11px] font-black uppercase tracking-wide text-muted-foreground">External monthly commitment</p><p className="mt-1 text-lg font-black">{formatMoney(result.external_debt_monthly_commitment)}</p></div>
        <div className="rounded-xl border bg-background/70 p-3"><p className="text-[11px] font-black uppercase tracking-wide text-muted-foreground">Total existing exposure</p><p className="mt-1 text-lg font-black">{formatMoney(result.existing_loan_total)}</p></div>
      </div>
      {result.external_debts.length > 0 ? (
        <div className="mt-4 space-y-2">
          <p className="text-xs font-black uppercase tracking-wide text-muted-foreground">Tracked external obligations</p>
          {result.external_debts.map((debt) => (
            <div key={debt.id} className="grid gap-2 rounded-xl border bg-background/70 p-3 text-xs sm:grid-cols-[minmax(0,1.2fr)_repeat(3,minmax(110px,0.7fr))]">
              <div><p className="font-black">{debt.creditor}</p><p className="text-muted-foreground">Since {debt.started_on ? formatDate(debt.started_on) : "not recorded"}</p></div>
              <div><p className="font-black">{formatMoney(debt.current_balance)}</p><p className="text-muted-foreground">balance</p></div>
              <div><p className="font-black">{formatMoney(debt.installment_amount)}</p><p className="text-muted-foreground">{titleCase(debt.installment_frequency)} installment</p></div>
              <div><p className="font-black">{debt.remaining_installments ?? "—"}</p><p className="text-muted-foreground">installments left</p></div>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function Metric({ icon: Icon, label, value, hint }: { icon: typeof UsersRound; label: string; value: string; hint: string }) {
  return <Card className="rounded-3xl border-border/70 bg-gradient-to-br from-card to-primary/5"><CardContent className="flex items-start gap-4 p-5"><div className="rounded-2xl bg-primary/10 p-3 text-primary"><Icon className="h-5 w-5" /></div><div><p className="text-xs font-black uppercase tracking-wider text-muted-foreground">{label}</p><p className="mt-1 text-2xl font-black">{value}</p><p className="mt-1 text-xs text-muted-foreground">{hint}</p></div></CardContent></Card>;
}
