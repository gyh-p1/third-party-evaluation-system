# Evaluation Field Registry

Canonical names apply to HTTP JSON, persisted JSON artifacts, MCP responses, and report data. Python internal identifiers may use `snake_case`, but public serialization must use the names below.

## Candidate completion additions (2026-10-20)

These extend the unreleased AgentRunRequest 1.3 / source and comparison manifests 1.1. Existing released schemas remain byte-identical. Diagnostic detail is the existing extensible envelope, not a new EvidenceBundle field. [Scope and regressions](../../docs/evaluator-optimization-completion-2026-10-20.md).

| Field / kind | Owner / consumer | Meaning and constraints |
|---|---|---|
| `captureRawOutput` / role and Agent manifest | Author / VM Agent and Controller | Explicit boolean, false by default. True requests bounded original byte evidence; it does not authorize new execution or classify stream writers |
| `buildValidation` / role and Agent manifest | Author / fixed platform syntax backend | kind=powershell-parser, schemaVersion=1.0, 1–128 unique source-relative files, optional interpreter=pwsh/powershell (default pwsh, no fallback). Mutually exclusive with buildCommand; no sample execution |
| `RAW_STREAM_CAPTURE.detail` 1.0 | VM Agent / Controller receipt and closure | Exact phase/channel/ref, bounded contentBase64, captured digest/size, stream digest/size, captureComplete/truncated. Full rawArtifactRef only if complete/untruncated; prefixes never impersonate full streams. Decoder is semantic owner; no unrequested persistence or arbitrary paths |
| `PLATFORM_PARSER_WITNESS.detail` | Fixed parser / Controller pre-comparison and closure | File hashes, bounded error locations/counts, interpreter and validator digest. Verification covers exact declared syntax inputs, not library loading; shell 0 without a witness cannot PASS |
| `LEGACY_POWERSHELL_PARSER_UNVERIFIED` / diagnostic | Agent and Controller / independent build/code validity | Recognized generic PowerShell parser/-Command invocations retain their actual exit/streams, but no witnessed file consumption means inconclusive syntax, not a conversion defect or PASS |
| `PROCESS_LAUNCH_PROVENANCE.detail` and launch fingerprints | VM Agent / original bundle and human layers | OS process snapshot and executable hash when observable; argv and offered stdin hashes. Snapshot OBSERVED does not establish application input consumption or individual output writers |
| `abi`, `sdk`, `linker`, `toolchainDetailScope` / health toolchain inventory | Fixed system-tool queries / reviewer | Reported default target/installed SDK list/linker locator; not per-build flags or proof that linker actually ran. Unobserved values remain null |
| `offlineDependencyInventory` / health; OfflineDependencyCatalog 1.0 | Platform supply maintainer / VM Agent | Pinned catalog and bounded artifact verification; declared availability, artifact status and installation verification remain separate. No imports, installers or downloads |
| OracleConsumption 1.0 / GET oracle-consumption | Controller / reviewer | Frozen profile/input hashes, record/bundle/obligation links, NOT_REQUESTED/NOT_EVALUATED/ASSESSED/UNVERIFIED, original assessmentStatus, counts. Read-only; inputCoverage and branchCoverage remain UNVERIFIED |
| `supportedRawStreamCaptureVersions`, `supportedBuildValidations`, `supportedOracleConsumptionVersions`, `supportedPowerShellParserInterpreters`, `acceptedClassifierSha256` / health | Actual running components / callers | Explicit candidate capability and trust identities; absence is not support. The accepted classifier set is exact, configurable and independent from contractSetHash |

The global JobClosure 1.0 programOutputProvenance stays UNVERIFIED. More detailed bounded facts do not widen its published meaning or invent VERIFIED business provenance.

## Current platform additions (2026-10-11)

2026-10-20 candidate additions (not deployed):

| Field / kind | Owner / consumer | Meaning and constraints |
|---|---|---|
| `buildTimeoutSeconds`, `runTimeoutSeconds` / AgentRunRequest 1.3; SourcePreflightManifest 1.1; comparison manifest 1.1 | Author / Controller and VM Agent | Optional integer 1–3600; per-phase override of legacy manifest.timeoutSeconds, then InputProfile.timeoutSeconds, then 20. Build-only forbids run budget. Older schemas unchanged and reject these fields |
| `artifacts[].name/path/applicable/status/reason`, `closureComplete`, `cleanupConfirmed` / JobArtifactReadiness 1.0 | Controller / GET job artifact-readiness | available/pending/missing/not-applicable/invalid; availability does not imply successful compilation, closure or cleanup. null cleanup is unknown. Snapshot across files is not atomic |
| `details`, `serverTimeUtc` / admission error HTTP detail | Admission gate / submitter | Bounded differing identity fields and file names/counts; UTC instant actually used to validate authorization; no authorization values or source text echoed |
| `supportedAgentRunRequestVersions`, `toolchainInventory` / Agent health and role identity snapshot | VM Agent / Controller and reviewer | Actual protocol versions; startup executable availability with optional bounded fixed version probes. Unknown version/ABI/SDK/linker remain null, not proof of the compiler selected by a submitted command |
| `supportedComparisonManifestVersions`, `supportedSourcePreflightManifestVersions`, `supportedArtifactReadinessVersions` / Controller health | Controller / caller | Explicit supported input and read-only inventory protocol versions; absent lists do not imply support for newly added fields/routes |
| `PHASE_TIMEOUT_BUDGETS`, `BUILD_TIMEOUT`, `COMMAND_INVOCATION`, `COMMAND_LAUNCH_FAILED` / collectorDiagnostics | VM Agent / independent stage diagnostics | Existing extensible diagnostic format. Effective frozen budgets, timeout distinct from compiler error, argv SHA (no inline code/environment), and OS launch phase/category. Input consumption remains UNVERIFIED |

See [implementation and verification](../../docs/evaluator-optimization-2026-10-20.md) for compatibility and remaining work.

These independent kinds do not widen previously published schemas. Actual consumers are in [the work package](../../docs/platform-revision.md); executed tests, environment and remaining acceptance are in [the regression record](../../docs/platform-regression-2026-10-11.md). `status` is scoped to its containing artifact; it is not an alias for a verdict.

| Field / kind | Owner / consumer | Meaning and constraints |
|---|---|---|
| `conversionDirection` / SourcePreflightManifest 1.0 | Case author / admission gate | Source plus intended target language; source-only has no target tree or runner |
| `sourceRuntime`, `executionAssessment`, `baselineAssessment`, `evidenceBundleRef`, `cleanup` / SourcePreflightReport 1.0 | Evaluation Core / Controller and external preflight consumer | Single-role runtime; execution completed/inconclusive/not-requested; critical frozen supported assertions PASS/UNVERIFIED/NOT_APPLICABLE; source bundle ref or null; actual cleanup/not-started/unknown, independent from build |
| `complete`, `cleanupConfirmed`, `cleanupRecords`, `issues`, `artifactDigests`, `roles`, `oracleStatus`, `programOutputProvenance`, `checkedAt` / JobClosure 1.0 | Controller closure / FINISHED gate and API | Stage-applicable evidence read-back, exact SHA digests and cleanup outcomes; roles contain build/execution/frozenSourceObligations; oracle and output provenance independent; provenance remains UNVERIFIED. Completeness does not imply functional PASS |
| `status`, `httpStatus`, `responseBodyRef`, `errorType`, `updatedAt` / AgentCallRecord 1.0 | AgentClient / closure | Actual PREPARING/SENDING/RESPONSE_RECEIVED/TRANSPORT_ERROR boundary; HTTP status and exact raw-body path when received; error type without secret exception payload |
| `annotationId`, `author`, `reason`, `note`, `supersedes`, `originalVerdictUnchanged`, `createdAt` / JobAnnotation 1.0 | Controller append-only API / reviewers | Bounded annotation, same-job supersedes chain; originalVerdictUnchanged=true; author is declared, not authenticated signature |
| `submissionId`, `submissionIdentity` / submission form and request snapshot | Controller / manual retry and recovery | Optional bounded key bound to capsule bytes, classification/authorization hashes and case/runtime/kind; reuse returns original job and never replays changed inputs |
| `jobKind`, `sourceOs`, `sourceLang`, `closureBlocked` / job-state HTTP | Controller / caller | Comparison or source-preflight; source runtime metadata for source-only; closureBlocked prevents treating INFRA_ERROR as finished |
| `implementationIdentity`, `components`, `available`, `restartRequired` / health; `controllerIdentity` / request | Controller and Agent / preflight, API consumer | Startup fingerprints of actual product .py files, with evaluationCore; current-file drift requires restart; not dependency/toolchain/loaded-memory/isolation proof |
| `supportedJobKinds` / Controller health | Controller / callers | Comparison and source-preflight; actual availability still requires matching contract set, managed runners and applicable safety readiness |
| `jobCreated`, `retryAfterSeconds`, `action` / busy detail | Controller / submitters | jobCreated=false, unknown ETA=null; no automatic queue or retry guarantee |
| `comparisonOptions`, `workspace_path_pairs` / request and comparison config reason | Controller / comparator | Existing snake_case configuration keys retained as exact nested configuration snapshot; v2 explicit paired absolute directory prefixes only, never broad path or timing erasure |

## Existing canonical fields

| canonicalName | jsonType | allowedValues | nullable | owner | meaning | introducedIn | legacyAliases |
|---|---|---|---:|---|---|---|---|
| `schemaVersion` | string | semantic version | no | Contract | Contract version of the containing artifact | 1.0 | numeric `schemaVersion` |
| `kind` | string | schema-defined discriminator | no | Contract | Selects the canonical schema | 1.0 | - |
| `jobId` | string | non-empty | no | Controller | Stable evaluation job identity | 2.0 | `job_id` |
| `caseId` | string | non-empty | no | Evaluator | Stable case identity | 1.0 | `case_id` |
| `runRole` | string | `source`, `target` | no | Controller | Identifies which artifact role an Agent request or evidence bundle represents | 1.0 | `run_role` |
| `manifest` | object | AgentRunRequest manifest | no | Controller | Role-specific build/run commands sent to the Agent | 1.0 | snake_case command members |
| `evaluationMode` | string | `build-only` in AgentRunRequest 1.2 / EvaluationReport 3.2; `build-and-run` or `build-only` in comparison/source-preflight manifest and SourcePreflightReport | no when present | Controller / Case author | Source-preflight requires an explicit mode; absence only in comparison manifest retains the old build-and-run path | AgentRunRequest 1.2 / EvaluationReport 3.2 / SourcePreflight 1.0 | - |
| `buildAssessment` | object or string by kind | EvaluationReport: source/target object; SourcePreflightReport: scalar `passed`, `failed`, `inconclusive` | no | Evaluation Core | Actual build status/integer exit code; timeout/launch failure/missing evidence inconclusive; separate from functionality | EvaluationReport 3.2 / SourcePreflightReport 1.0 | - |
| `supportedEvaluationModes` | array | `build-and-run`, `build-only` | no | Controller / Agent | Modes advertised by health; availability still requires matching contract hashes, runner readiness and isolation | build-only extension | - |
| `files` | array | AgentRunRequest file entries | no | Controller | Selected role files and verified fixtures sent to the Agent | 1.0 | - |
| `contentBase64` | string | base64 text | no | Controller | Encoded Agent request file content | 1.0 | `content_b64` |
| `inputProfile` | object | InputProfile | no | Controller | Canonical execution and observation conditions sent to the Agent | 1.0 | `input_profile` |
| `functionalProfile` | object | FunctionalProfile 1.0 | no in InputProfile 1.1; absent in 1.0 | Case author / Controller | Frozen positive behavior assertions and required observation dimensions; embedded in the hashed InputProfile | InputProfile 1.1 | - |
| `obligationId` | string | unique within FunctionalProfile | no | Case author | Stable behavior obligation identity | FunctionalProfile 1.0 | - |
| `requiredDimensions` | array | output, filesystem, processes, registry, network | no | Case author | Evidence dimensions required before an obligation can pass | FunctionalProfile 1.0 | - |
| `assertions` | array | channel, JSON pointer, expected JSON value | no | Case author | Independent expected behavior assertions; current evaluator supports structured streams and exit code | FunctionalProfile 1.0 | - |
| `functionalAssessment` | object | FunctionalAssessment 1.0 | separate artifact | Controller / Evaluation Core | Supplemental per-obligation tri-state assessment; does not overwrite canonical verdicts | FunctionalAssessment 1.0 | - |
| `profileHash` | string | SHA-256 | no | Evaluation Core | Canonical hash of the frozen FunctionalProfile | FunctionalAssessment 1.0 | - |
| `functionalAssessment.inputProfileHash` | string | SHA-256 | no | Evaluation Core | Binds the supplemental assessment to the same source/target InputProfile identity | FunctionalAssessment 1.0 | - |
| `caseStatus` | string | PASS, FAIL, INCONCLUSIVE | no | Evaluation Core | Aggregate status of critical obligations in the supplemental assessment | FunctionalAssessment 1.0 | - |
| `runtime` | object | schema-defined runtime identity | no | Controller or Agent | Requested or observed runner OS, architecture, snapshot, and identity | 1.0 | - |
| `selectedRunner` | string | configured runner ID | no | Controller | Physical runner identity inside AgentRunRequest and EvidenceBundle runtime; not a top-level EvaluationReport 3.0 field | 1.0 | `selected_runner` |
| `jobStatus` | string | `JobStatus` enum | no | Controller | Controller orchestration completion state | 2.0 | root `status` |
| `jobPhase` | string | `JobPhase` enum | no | Controller | Current source/target lifecycle phase | 2.0 | root `phase` |
| `runs` | object | exactly `source`, `target` | no | Controller | Role-specific runtime, runner, execution, lifecycle, and failure facts in EvaluationReport | 3.0 | - |
| `runner` | object or null | schema-defined physical runner identity | yes | Controller | Runner selected for one report role; null when no runner was assigned | 3.0 | top-level `selectedRunner` in report 2.0 |
| `runnerId` | string | configured runner ID | no | Controller | Stable physical runner ID inside a role's runner group | 3.0 | report 2.0 `selectedRunner` |
| `execution` | object | `performed`, `evidenceBundleRef` | no | Controller | Whether the role reached Agent `/run` and where its canonical evidence was persisted | 3.0 | report 2.0 bundle reference fields |
| `runs.*.execution.performed` (3.2) | boolean | false | no | Controller | Sample execution was not requested; calling Agent /run for compilation alone does not set this true; evidenceBundleRef still references compiler evidence | EvaluationReport 3.2 | - |
| `lifecycle` | object | preflight, cleanup, contamination, environment result | no | Controller | Role-specific environment lifecycle facts | 3.0 | report 2.0 `environment` |
| `outcome` | object | verdicts, coverage, environment summary, failure, reason | no | Controller | Canonical job-level conclusions projected from role facts and comparison evidence | 3.0 | report 2.0 top-level verdict fields |
| `isolation` | object or null | schema-defined isolation attestation | yes | Controller / Evaluation Core | Optional network-isolation attestation (C7): declared egress policy plus `verifiedBy` runtime-checkable evidence, the `permitted` gate decision, and declaration-vs-observation `alarms`; absent for jobs without an egress permit | 3.0 / 3.1 | - |
| `comparisonRef` | string or null | non-empty Controller evidence identity when present; may be a URI, absolute identity, or opaque reference | yes | Controller | Identifies the canonical ComparisonResult in Controller evidence space; consumers must not interpret it as a local filesystem path | EvaluationReport 2.0 / 3.0 | - |
| `executionStatus` | string | `executionStatus` enum | no | Agent | Whether process execution produced complete evidence | 1.0 | step `success` |
| `runVerdict` | string | `runnable`, `partial-runnable`, `not-runnable`, `blocked`; 3.2: `not-evaluated` | no | Evaluator | Target executability conclusion; build-only 3.2 explicitly makes no execution claim | 2.0 / 3.2 | - |
| `codeVerdict` | string | `codeVerdict` enum | no | Evaluator | Final code conclusion from all evidence layers | 2.0 | `finalVerdict`, `finalStatus` |
| `behaviorVerdict` | string | `behaviorVerdict` enum | no | Comparator | Source/target behavior consistency conclusion | 1.0 | `behaviorComparison.status` |
| `environmentStatus` | string | `environmentStatus` enum | no | Controller | Environment cleanliness and availability conclusion | 2.0 | derived environment state |
| `runnerStateAfter` | string | `runnerStateAfter` enum | no | Controller | Managed runner state after cleanup | 2.0 | `runner_state_after` |
| `evidenceCoverage` | object | schema-defined coverage | no | Report builder | Applicable, observed, matched, and unresolved comparison counts; not proof of frozen path coverage, output provenance or isolation | EvaluationReport | - |
| `evidenceCoverage.sufficientDimensions` | integer | 0–5; optional field | no | Report builder | Legacy name for applicable AND observed dimensions with matched/mismatched/semantic-match status; comparison conclusiveness only | EvaluationReport 3.0 / 3.1 / 3.2 | - |
| `evidenceCoverage.insufficiencyReasons` | array | strings; optional field | no | Report builder | Lists applicable dimensions lacking observed, conclusive comparison evidence; does not replace raw observations or frozen obligations | EvaluationReport 3.0 / 3.1 / 3.2 | - |
| `failure` | object or null | schema-defined failure | yes | Owning component | Typed failure without overriding independent conclusions | 1.0 | `failure_type`, `result.reason` |
| `verdictReason` | string | non-empty | no | Evaluator or Comparator | Human-readable reason for the adjacent verdict | 1.0 | root `reason` |
| `artifactHash` | string | `sha256:<hex>` | no | Contract | Role-neutral hash of source or target artifact | 1.0 | `sourceHash` |
| `artifactLanguage` | string | normalized language id | no | Contract | Role-neutral source or target language | 1.0 | `sourceLang`, `sourceLanguage` |
| `inputProfileHash` | string | `sha256:<hex>` | no | Contract | Identity of source/target input conditions | 1.0 | runtime args hash |
| `baselineReference` | object | BaselineReference | no | Controller | Artifact, snapshot, toolchain, and collector identity | 1.0 | `sourceBaseline` metadata |
| `observations` | object | five evidence dimensions | no | Agent | Output, filesystem, process, registry, and network facts | 1.0 | sandbox evidence fields |
| `collectorDiagnostics` | array | diagnostic objects | no | Agent | Collector limitations and failures | 1.0 | evidence strings |
| `createdAt` | string | UTC ISO-8601 | no | Producer | Artifact creation time | 1.0 | mixed timestamp fields |
| `batchId` | string | non-empty | no | Batch coordinator | Stable identity of one remote batch run | BatchProgress 2.0 | - |
| `registry` | object | `path`, `sha256` | no | Batch registry | Immutable Registry file identity captured when the batch is created | BatchProgress 2.0 | - |
| `registry.path` | string | non-empty | no | Batch registry | Path of the registered case set | BatchProgress 2.0 | - |
| `registry.sha256` | string | `sha256:<64 lowercase hex>` | no | Batch registry | Digest used to detect registry drift | BatchProgress 2.0 | - |
| `denominatorPolicy` | string | `all-registered-cases` | no | Batch registry | Registry-owned metric denominator policy projected into BatchReport | Batch Registry 3.0 / BatchReport 1.0 | - |
| `acceptanceProfile` | object | schema-defined thresholds and scope | no | Batch registry | Immutable acceptance profile selected by Registry and projected into the formal report | BatchReport 1.0 | - |
| `acceptanceProfile.profileId` | string | `single-file-100` | no | Batch registry | Acceptance profile identity | BatchReport 1.0 | - |
| `acceptanceProfile.scope` | string | `single-file` | no | Batch registry | Acceptance scope | BatchReport 1.0 | - |
| `acceptanceProfile.minimumCaseCount` | integer | `100` | no | Batch registry | Minimum registered cases required for formal acceptance | BatchReport 1.0 | - |
| `acceptanceProfile.minimumSyntaxCorrectnessRate` | number | `0.95` | no | Batch registry | Formal syntax correctness threshold | BatchReport 1.0 | - |
| `acceptanceProfile.minimumFunctionalCorrectnessRate` | number | `0.85` | no | Batch registry | Formal functional correctness threshold | BatchReport 1.0 | - |
| `workflowStatus` | string | batch or case schema enum | no | Batch coordinator | Recovery-oriented orchestration state; never a code-quality verdict | BatchProgress 2.0 | - |
| `activeCaseId` | string or null | non-empty when present | yes | Batch coordinator | The single case currently owned by the batch coordinator | BatchProgress 2.0 | - |
| `cases` | array | BatchProgress case objects | no | Batch coordinator | Ordered recovery ledger for registered cases | BatchProgress 2.0 | - |
| `ordinal` | integer | at least 1 | no | Batch registry | Stable one-based case order | BatchProgress 2.0 | - |
| `workflowPhase` | string | BatchProgress phase enum | no | Batch coordinator | Persisted phase used for safe resume | BatchProgress 2.0 | - |
| `terminalReason` | string or null | `report-persisted`, `environment-blocked`, `workflow-error`, `skipped-by-policy` | yes | Batch coordinator | Explains terminal workflow state without replacing Controller verdicts | BatchProgress 2.0 | - |
| `attemptCount` | integer | at least 0 | no | Batch coordinator | Number of case attempts created | BatchProgress 2.0 | - |
| `repairRounds` | integer | at least 0 | no | Batch coordinator | Number of completed repair rounds | BatchProgress 2.0 | - |
| `source` | object | artifact identity | no | Batch registry | Registered source role identity | BatchProgress 2.0 | - |
| `target` | object | artifact identity | no | Batch registry | Registered target role identity | BatchProgress 2.0 | - |
| `source.relativePath`, `target.relativePath` | string | non-empty | no | Batch registry | Role path relative to its governed root | BatchProgress 2.0 | - |
| `source.language`, `target.language` | string | non-empty | no | Batch registry | Normalized role language identity | BatchProgress 2.0 | - |
| `source.os`, `target.os` | string | `windows`, `linux` | no | Batch registry | Required role operating system | BatchProgress 2.0 | - |
| `source.arch`, `target.arch` | string | non-empty | no | Batch registry | Required role architecture | BatchProgress 2.0 | - |
| `artifactPath` | string or null | non-empty when present | yes | Batch coordinator | Persisted translated artifact directory reference | BatchProgress 2.0 | - |
| `reportPath` | string or null | non-empty when present | yes | Batch coordinator | Persisted canonical Controller report reference | BatchProgress 2.0 | - |
| `resultPath` | string or null | non-empty when present | yes | Batch coordinator | Persisted canonical Controller result JSON reference for one Controller attempt | BatchProgress 2.0 | - |
| `controllerAttempts` | array | controller attempt objects | no | Batch coordinator | Ordered Controller submission and report history | BatchProgress 2.0 | - |
| `attemptNumber` | integer | at least 1 | no | Batch coordinator / Diagnostic projector | One-based Controller or diagnostic attempt identity | BatchProgress 2.0 / DiagnosticResult 1.0 | - |
| `functionallyEligible` | boolean | true, false | no | Diagnostic projector | True only when every critical capability is mechanically `matched` or `semantic-pass`; diagnostic-only and does not replace formal acceptance metrics | DiagnosticResult 1.0 | - |
| `controllerJobId` | string | non-empty | no | Controller | Stable job identity captured immediately after submission | BatchProgress 2.0 | - |
| `submittedAt` | string | RFC 3339 date-time | no | Batch coordinator | Controller submission time | BatchProgress 2.0 | - |
| `completedAt` | string or null | RFC 3339 date-time when present | yes | Batch coordinator | Controller completion time | BatchProgress 2.0 | - |
| `lastError` | object or null | typed batch error | yes | Batch coordinator | Last orchestration error without overriding code facts | BatchProgress 2.0 | - |
| `lastError.code` | string | non-empty | no | Error owner | Stable error code | BatchProgress 2.0 | - |
| `lastError.message` | string | non-empty | no | Error owner | Human-readable error detail | BatchProgress 2.0 | - |
| `lastError.owner` | string | non-empty | no | Error owner | Component responsible for the error | BatchProgress 2.0 | - |
| `lastError.retryable` | boolean | true, false | no | Error owner | Whether policy permits a retry | BatchProgress 2.0 | - |
| `diagnosticProfile` | object | DiagnosticProfile | no | Batch registry | Declares case-specific critical capabilities and evidence paths before evaluation | DiagnosticProfile 1.0 | - |
| `profileVersion` | string | `1.0` | no | Contract | Diagnostic profile version | DiagnosticProfile 1.0 | - |
| `criticalCapabilities` | array | non-empty, unique capability declarations | no | Batch registry | Case-specific weighted capabilities | DiagnosticProfile 1.0 | - |
| `capabilityId` | string | non-empty; kebab-case | no | Batch registry / Diagnostic projector | Registry-declared capability identity | DiagnosticProfile 1.0 / DiagnosticResult 1.0 | - |
| `weight` | integer | 1–100 | no | Batch registry | Capability contribution weight | DiagnosticProfile 1.0 / DiagnosticResult 1.0 | - |
| `evidenceDimensions` | array | `output`, `filesystem`, `processes`, `registry`, `network` | no | Batch registry | Evidence dimensions applicable to a capability | DiagnosticProfile 1.0 | - |
| `pathPrefixes` | array | non-empty unique strings | no | Batch registry | Evidence paths mechanically associated with a capability | DiagnosticProfile 1.0 | - |
| `critical` | boolean | true, false | no | Batch registry | Whether the capability gates formal functional eligibility | DiagnosticProfile 1.0 / DiagnosticResult 1.0 | - |
| `capabilities` | array | diagnostic capability results | no | Diagnostic projector | Evidence-derived capability results selected by the containing DiagnosticResult | DiagnosticResult 1.0 | - |
| `capabilities[].status` | string | DiagnosticResult capability status enum | no | Diagnostic projector | Evidence-derived capability conclusion | DiagnosticResult 1.0 | - |
| `capabilities[].earned` | number or null | 0–100 | yes | Diagnostic projector | Earned capability weight; null for unobserved or not-applicable evidence | DiagnosticResult 1.0 | - |
| `capabilities[].evidenceRefs` | array | unique non-empty strings | no | Diagnostic projector | Canonical evidence references supporting the capability result | DiagnosticResult 1.0 | - |
| `capabilities[].summary` | string | non-empty | no | Diagnostic projector | Concise capability result explanation | DiagnosticResult 1.0 | - |
| `defects` | array | DiagnosticResult defect objects | no | Diagnostic projector | Evidence-backed defect classifications | DiagnosticResult 1.0 | - |
| `failureOwner` | string | non-empty | no | Diagnostic projector | Component or evidence layer owning a defect | DiagnosticResult 1.0 | - |
| `defectKind` | string | DiagnosticResult defect enum | no | Diagnostic projector | Evidence-backed defect classification | DiagnosticResult 1.0 | - |
| `defects[].evidenceRefs` | array | unique non-empty strings | no | Diagnostic projector | Canonical evidence references supporting a defect | DiagnosticResult 1.0 | - |
| `defects[].summary` | string | non-empty | no | Diagnostic projector | Concise defect explanation | DiagnosticResult 1.0 | - |
| `recommendedTarget` | string or null | non-empty when present | yes | Diagnostic projector | Non-authoritative candidate improvement location | DiagnosticResult 1.0 | - |
| `score` | object | `earned`, `possible`, `coverage`, `normalized` | no | Diagnostic projector | Mechanical diagnostic score summary | DiagnosticResult 1.0 | - |
| `score.earned` | number or null | 0–100 | yes | Diagnostic projector | Total earned weight; null when no capability is evaluable | DiagnosticResult 1.0 | - |
| `score.possible` | number | 0–100 | no | Diagnostic projector | Total evaluable capability weight | DiagnosticResult 1.0 | - |
| `score.coverage` | number | 0–1 | no | Diagnostic projector | Evaluated weight divided by declared weight | DiagnosticResult 1.0 | - |
| `score.normalized` | number or null | 0–1 | yes | Diagnostic projector | Earned divided by possible; null when possible is zero | DiagnosticResult 1.0 | - |
| `registeredCaseCount` | integer | at least 1 | no | Batch registry | Immutable formal denominator for the batch | BatchReport 1.0 | - |
| `completedCaseCount` | integer | at least 0 | no | Batch coordinator | Cases that reached terminal workflow state | BatchReport 1.0 | - |
| `overallVerdict` | string | `passed`, `failed-threshold`, `incomplete`, `development-only`, `invalid-evidence` | no | Batch metrics | Mechanical overall acceptance conclusion | BatchReport 1.0 | - |
| `metrics` | object | exactly nine metric objects | no | Batch metrics | Aggregated fixed, evaluable, runnable, deliverable, environment, first-attempt and Repair measures | BatchReport 1.0 | - |
| `syntaxCorrectness` | object | metric object | no | Batch metrics | Formal syntax correctness against registered cases | BatchReport 1.0 | - |
| `functionalCorrectness` | object | metric object | no | Batch metrics | Formal functional correctness against registered cases | BatchReport 1.0 | - |
| `evaluableFunctionalCorrectness` | object | metric object | no | Batch metrics | Functional correctness over evaluable cases for diagnosis only | BatchReport 1.0 | - |
| `deliverableRate` | object | metric object | no | Batch metrics | Deliverable case rate | BatchReport 1.0 | - |
| `environmentBlockedRate` | object | metric object | no | Batch metrics | Environment-blocked case rate | BatchReport 1.0 | - |
| `runnableRate` | object | metric object | no | Batch metrics | Runnable Controller outcome rate against registered cases | BatchReport 1.0 | - |
| `firstAttemptFunctionalCorrectness` | object | metric object | no | Batch metrics | First-attempt functional correctness against registered cases | BatchReport 1.0 | - |
| `repairGainRate` | object | metric object | no | Batch metrics | Repaired cases that changed from functionally incorrect to correct | BatchReport 1.0 | - |
| `repairRegressionRate` | object | metric object | no | Batch metrics | Repaired cases that changed from functionally correct to incorrect | BatchReport 1.0 | - |
| `evidenceIssues` | array | typed evidence integrity issues | no | Batch report loader | Schema, sidecar, identity, and ref conflicts | BatchReport 1.0 | - |
| `slices` | object | language, platform, capability arrays | no | Batch metrics | Mechanical slices using only declared registry/diagnostic labels | BatchReport 1.0 | - |
| `defectClusters` | array | mechanical defect groups | no | Batch diagnostics | Defects grouped by owner, kind, capability and recommended target | BatchReport 1.0 | - |
| `repairEffectiveness` | object | first/final counts, defect and score deltas | no | Batch diagnostics | Mechanical aggregation across first and final diagnostic attempts | BatchReport 1.0 | - |
| `metrics.*.numerator` | integer | at least 0 | no | Batch metrics | Cases satisfying the metric predicate | BatchReport 1.0 | - |
| `metrics.*.denominator` | integer | at least 0 | no | Batch metrics | Metric denominator; formal metrics use `registeredCaseCount` | BatchReport 1.0 | - |
| `metrics.*.rate` | number or null | 0–1 | yes | Batch metrics | Numerator divided by denominator, or null for zero denominator | BatchReport 1.0 | - |
| `metrics.*.threshold` | number | 0–1 | no | Batch metrics | Threshold applied to the metric | BatchReport 1.0 | - |
| `metrics.*.meetsThreshold` | boolean | true, false | no | Batch metrics | Mechanical threshold comparison | BatchReport 1.0 | - |

## Alias Rule

If both a legacy alias and its canonical field are present, adapters must reject the object. They must not choose one value or silently overwrite either value.
