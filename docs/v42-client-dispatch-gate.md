# V4.2 派发前检查与服务端强制

> 本地源码已加入 Controller 服务端 admission。已运行的旧 Controller 进程仍可能加载旧构建；开始任何 V4.2 claim 前，须以认证 `/view` 核对 `controllerBuild` 与当前源码指纹一致。服务端指纹不匹配或无法核验时停止派发。

原生 Agent 关联前，可运行 `python -B scripts/native_identity.py --url <loopback-url> --token-file <file> --run-dir <run> --run-id <run-id> --task-id <task-id> --agent-id <真实spawn返回的ID> --output <新的run内文件>`，从实时认证视图生成包含 `protocol_version` 的 attempt 身份；该工具不验证所传 Agent ID 是否真实，协调者仍须核对原生工具回执。输出文件独占创建，不能覆盖已有回执。

合成只读任务若标为 `v42_answer` 或使用 `v42-question:`，完成时仍须满足该节点的法源与教材证据检查；无真实领域证据的测试不能借用该标签冒充专业答题，也不能编造证据或放宽完成门禁。使用专门的非答题节点验证纯只读派发，或在获批计划中提供可核验的合法测试领域材料，分别报告覆盖范围。

适用范围：经审批的 V4.2 计划中，实质答题节点设置 `stage: v42_answer`，每个分配题目增加一个 `criterion_id: v42-question:<题号>`。客户端和 Controller 服务端都会检查这些标记；Controller 在新建计划、计划修订、claim/start 及 complete 边界重新执行对应检查。未标记的历史节点无法可靠识别为 V4.2，不自动受保护，须先经批准的计划修订补齐标记。该规则是 Controller 应用层强制，不是操作系统文件隔离。

## 输入与来源

新建 V4.2 答题计划须有上游 `v42_source_lock` 节点；来源节点完成前，客户端校验 `result.v42_source_manifest` 与当前真实 attempt 身份、独立 review 中清单哈希、题源文件和双路径哈希，并要求清单与题源都列入输出。Controller 在服务端重新执行 source-lock 完成检查；原生 Agent、Controller 状态与专业核验仍分别记录。旧版未标记节点须先批准修订再派发。

电子原题应使用 `question_source_kind: born_digital` 与 `question_source`，源文件是 UTF-8 JSON `{questions:[{question_id,question_text}]}`。派发门禁使用 `--question-source` 和 `--source-alignment`；电子原文、题目清单与独立对账逐字一致，并保留来源清单及双哈希。纸质扫描仍使用既有 `--question-scan` 和 `--scan-alignment`；不得将电子文本标成扫描件。哈希和独立身份字段只证明绑定，不证明来源真实性或复审者实际阅读。

先由已接受的 SOURCE_LOCK 节点登记原题扫描，保留真实 attempt、lease、dispatch、Agent 身份和逐项双路径哈希。其 source manifest 必须是该节点经 Controller 接受的产物，含 `run_id`、`plan_version`、`node_id`、`attempt_id`、`lease_epoch`、`dispatch_id`，以及 `id: question_scan` 的双路径哈希记录。独立复审者在同一 attempt 的 Controller `review` 证据中写入 `note:source-manifest-sha256:<小写完整SHA-256>`；完成后修改 manifest 会导致后续派发被拒。原题扫描副本、材料副本和以下 JSON 均放在该 run 内。

- `preflight`：V4.2 `preflight_task` 的 `task-preflight.json`，包含逐题 contract、原始 preflight 文件和独立阅读清单的路径及哈希；指定阅读材料路径须指向 run 内可核验副本。

答题前可使用 V4.2 `workflow_entry.py --question-set-file <题集> --dispatch-preflight` 生成多题派发预检，无需虚构最终答案；仍需提供该入口要求的授权、动态运行证据和其他参数。该模式的 `completion_allowed` 始终为 false，缺失阅读材料仍阻断相应题目。完成后进行任务级最终预检时仍须提供 `--answer-file`，不能将派发预检冒充最终验收。

生成派发门禁时，输出回执同时包含 `completion_contract`：列明完成该答题节点所需的逐题产物、法源、基础教材及 attempt 身份绑定，以及 `review_handoff_requirements` 中后续 `not_found` 候选复核文件和哈希要求。领取前协调者须核对任务范围、产物责任和证据获取方式，并将其传给执行 Agent；如果任务明确禁止所需产物或不涉及法律/教材证据，应调整计划类型或范围，不能靠虚构材料通过。该清单的 `readiness: NOT_VERIFIED` 明确表示它不证明材料可取得、观点正确或专业复审已完成，也不会替代领取前现有检查。
- `scan_alignment`：含 `run_id`、`question_scan_sha256` 与 `items`；每题一行含 `question_id`、扫描页核验的 `source_map_question`、`source_subquestions`、`exact_original_question_match: true`、`subquestion_alignment: MATCH`、不同的 `transcriber_id` 与 `reviewer_id`。这些字段是人工/Agent 复核记录，程序不能证明扫描文字或人员独立性。
- `registry_receipt`：含 `run_id`、`plan_version`、`receipt`；`receipt` 为逐题 V4.2 preflight 内真实的 `registry_load_receipt`。客户端每次重新加载当前 V4.2 注册规则并核对回执，不接受单独的 `status: passed`。
- `work_package`：含 `run_id`、`plan_version`、`task_id`、`source_lock_task_id`、`question_ids`、全部 `criterion_ids`、`required_evidence_by_question`。每个分配题目分别要求 `argument`、`law`、`textbook`、`case`，具体不适用项由专业复审记录，不能静默省略。

`work_package` 还必须包含 `professional_package` 和 `runtime_package` 两个 run 内 `{path, sha256}` 引用。领取前重读并校验两个文件，按当前已消费审批重新转换专业包，比较运行包全部字段与题号；缺失、篡改或转换结果不一致均阻断。已存在的旧 gate 需要重新生成，不能靠省略引用回退。

专业包的 `acceptance_criteria` 必须逐项包含已批准节点的验收项，格式为 `criterion_id: 原计划说明`。计划说明为空、运行包缺项或缺少原计划说明时阻断；应先经正常审批修订计划，不靠摘要中的 ID 清单代替实际交给 Agent 的验收条件。

专业包 `package_id` 可以与 Controller `task_id` 相同；若不同，已审批节点必须恰好包含一个 `criterion_id` 为 `v42-package:<package_id>` 的验收项，以显式绑定包与节点。缺少、重复或冲突的映射会阻断；该项仍属于 Controller 的正常验收条件。历史包不会自动获得映射，也不会自动恢复历史 run。

完成结果中的该 `v42-package:` 验收项须通过，且 `evidence` 包含 `note:v42-runtime-package-sha256:<运行包完整小写哈希>`；一般性的 note 不足以证明结果引用的是哪一份包。

答题节点提交完成前也会重算这两个文件的哈希；领取后被替换则阻断完成。这不能证明 Agent 已遵循文件内容，也不构成操作系统级隔离。

答题证据清单另须填写 `runtime_package_sha256`，与领取门禁绑定的运行包哈希一致。它是执行者对输入版本的声明，不是 Agent 已阅读、理解或遵循工作包的证明。

用户指定且与题目有关的补充教材应在派发前以 `supplemental_books_by_question: {题号: [完整书名]}` 写入工作包；完成时每本都须出现在证据清单 `supplemental_books` 并具有观点或检索记录。未核验可如实记入检索结果。程序不能自行识别用户指定教材是否被漏填，协调者须在派发前对照任务要求和材料清单。

## 生成和使用

审批消费后，使用 `python -B scripts/v42_dispatch_gate.py --run-dir <run> --controller-url <url> --token-file <file> --task-id <id> --preflight <file> --scan-alignment <file> --question-scan <file> --registry-receipt <file> --work-package <file> --source-manifest <file> --output <new-run-local-file>`。工具读取认证 `/view`、对输入计算 SHA-256、检查身份和证据并独占创建输出；不修改 Controller。缺项或不一致时不生成有效 Gate。

`controller_client.py --action claim ... --v42-dispatch-gate <file>`（推荐）及兼容别名 `--action start ... --v42-dispatch-gate <file>`，还有 `--command-file <file> --v42-dispatch-gate <file>`，都会在发送前复核；Controller 服务端对 `claim` 和 `start` 执行相同的 V4.2 证据检查。两种动作都会创建并消耗当前 attempt，`start` 不是绕过入口。revision 变化后需重新生成 Gate。对 strictly advanced 的已保存旧命令仅允许原样提交给 Controller 的幂等回放路径，不创建新命令或重派 Agent；同一 revision 的新领取必须通过检查。

Q10 未提供指定材料时，分配给 Q10 的节点阻断；仅分配其他题目的节点不因 Q10 单题缺口自动阻断。扫描映射仍须完整对账，例外及最终 Gate 按 V4.2 现有规则处理。业务验收、真实页图与 DOCX 渲染均须独立完成。

## 答题节点完成前的草稿证据

标记为 `v42_answer` 或具有 `v42-question:` 验收项的节点，提交 complete 时继续传入该次领取所用的 `--v42-dispatch-gate`。`result.v42_answer_evidence` 为 `{path, sha256}`，指向 run 内的 `v42_answer_evidence.v1` JSON；该 JSON 包含 `run_id`、`task_id`、`attempt_id`、`lease_epoch`、`dispatch_id` 和 `questions`。每题含 `question_id` 及 `answer`、`argument_plan`、`evidence_manifest` 三个 `{path, sha256}`，均列入 `result.artifact_paths`；论证计划的 `question_id` 和 `contract_sha256` 须与该次派发预检一致，并包含论证单元。每个论证单元必须绑定现行法依据及两本基础教材（另含计划声明的补充教材），并在对应答案段落写出“依据如何支持本观点”的解释；仅有关联 ID 不足以完成节点。证据清单必须含 `law_sources`、`textbook_evidence`、`textbook_searches`、`bibliography_checks`、`case_fact_sources` 五个数组。每个法源都须有 L1 文本真实性、L2 版本/效力、L3 规范功能、L4 事实适配与 `normative_function_matches` 的逐项核验记录；每项记录包含 `status=verified`、分析说明和至少一个 SHA-256 绑定的 run-local 证据文件，并另有当前版本、核验日期、效力来源 URL 与绑定文件。缺任一项或标记未核验时，客户端在向 Controller 发送 complete 前拒绝。每题均须分别提交两本基础教材的完整检索记录（检索范围、检索词、覆盖完成、候选已复核、结果状态及结论）；正面检索结果须有对应页图证据，未检出须有哈希绑定的候选复核记录。题目指定的补充教材另按题目逐题提交检索记录，不能由基础教材检索替代。每条正面教材观点须有唯一书目状态记录；著录无法核验时允许如实写 `status=not_verified` 并说明原因，但这只是透明记录，不构成专业验收通过。所有嵌套证据文件也必须在 `result.artifact_paths` 中列明并通过 run-local 哈希校验。案例题须登记案例来源。

该客户端门禁只验证证据结构、字段完整性、身份和文件哈希；它不能证明法条现行有效、教材引文逐字准确、观点可由引文推出或检索实质充分。独立复审与 V4.2 最终验收仍须作出这些专业判断。显式 `not_verified` 的书目状态可继续供复审披露；法源 L1-L4 未核验、检索未完成或其证据文件缺失则不能完成答题节点。

每条法源记录提供 `evidence_id`、`law_name`、`article`、`source_url`、run 内 `source_path`/`source_sha256`、`verification`（五项逐一含 `status`、`analysis`、`evidence_refs`）以及 `version_check`（版本、ISO 核验日期、效力来源 URL 和 `{path, sha256}`）。教材正面观点提供唯一 `evidence_id`、`book`、`chapter`、`print_page`、`quotation`、`view`、`page_image_reviewed=true` 及 run 内页图路径/哈希。每条检索提供唯一 `search_id`、书名、检索范围、非空检索词、完整覆盖和候选已复核标记；`search_status` 仅为 `direct_view_found` 或 `no_direct_view`，后者必须附哈希绑定候选复核文件。每条正面教材引用有一条书目状态；`verified` 时著录字段和来源文件必须齐全，`not_verified` 时写明原因并留待独立复审。程序重算所有 run-local 文件哈希，但不能据此证明法源现行有效、引文逐字一致、检索实质充分或观点成立。

答题节点 `result.results` 中每条 `v42-question:<题号>` 验收行须包含 `note:v42-answer-evidence-sha256:<证据包完整小写哈希>`，由 Controller 随完成回执保存。若文档节点的上游含此类答题节点，独立复审节点须依赖全部这些节点，且复审 JSON 的 `draft_evidence` 逐节点记录 `{task_id, path, sha256}`；路径和哈希须指向该节点已接受的产物并与完成回执一致。复审 Agent 与答题 Agent 不得相同。此绑定能证明复审记录指向的版本，不能证明复审者实际读懂或认可内容。

文档节点领取和完成前，客户端重读该证据包以及它引用的草稿、论证计划、证据清单与法源、教材页图、案例来源文件，逐一核对哈希；上游内容被替换后应回到复审环节，不把旧复审自动沿用。此检查不提供操作系统文件隔离，检查后仍可能发生外部并发改写。

对每条正面教材证据，独立复审 JSON 的 `textbook_reviews` 必须逐条包含 `task_id`、`question_id`、`evidence_id`、实际 `reviewer_agent_id`、`status: passed`、`quotation_matches_page: true`、`page_image_sha256`、`quotation`、`view` 和 `support_explanation`。复审身份须与 Controller 中已接受的复审节点一致，页图哈希、引文和观点须与草稿证据一致。该记录是可追溯的复审声明，不是程序自动核对图片或判断语义的证明；有疑点时须实际回看页图并退回修订。

草稿论证单元必须逐项覆盖预检契约的 `subtasks`，每项标注 `argument_id`、`claim`、`answer_text`、`requirement_ids` 与 `law_basis`。主张须出现在对应答案片段内，片段须实际存在于答案，法源编号须指向清单中的记录。该映射是可核对的最低结构，不等同于对论证支持关系作出专业判断。

答题节点完成前，客户端与 Controller 共用的 completion validator 还会检查 V4.2 论证计划结构：版本与题目路线必须注册并匹配契约；`requirements` 必须逐项对应原题小问及原文，并包含非空、唯一的 `required_claims`；每个 claim 必须恰好映射到一个论证单元；论证单元必须含 `claim_id`、`analysis`、`conclusion`、唯一答案片段和准确的 `answer_location`，且主张、分析、结论都在该片段内。结构缺失会在答题节点完成前阻断；该校验只证明结构与绑定，不证明法律或教材观点实质正确，独立 V4.2 复审与最终 Gate 仍然必需。

## 复审稿与 DOCX 源稿绑定

准备 V4.2 最终验收载荷草稿可执行 `python -B scripts/v42_prebuild_assemble.py --run-dir <run> --preflight <task-preflight.json> --docx-source <run内源稿> --run-id <run-id> --output <新run内JSON>`。适配器重算绑定文件哈希、核对题目、追踪行和注册回执，仅带入已有预检事实；输出 `DRAFT_NOT_ACCEPTED`，逐问保持 pending，不填写复审、法源、教材或文档通过结论。协调者须补齐真实证据并执行现有 V4.2 Gate；草稿不是放行结果。适配器不验证 DOCX 源稿与答案稿的版本关系，仍须独立复审和版本绑定。

可同时提供 `--controller-url` 和 `--token-file`，从认证同步视图登记已完成原生答题节点的哈希绑定证据清单。存在同题多个历史答题节点时，用可重复的 `--answer-node <节点ID>` 显式选择；不自动挑选最新版。该登记仅表明草稿产物与 Controller 回执对应，绝不代表专业复核通过。

每题登记答案、论证计划和证据清单三个实际输出路径与哈希，并与预检指定的整份答案作字节哈希比较。`SAME_BYTES` 只说明字节一致；`DIFFERENT_VERSION_REVIEW_REQUIRED` 也可能是逐题草稿与整合答案的正常差异，必须通过后续独立版本复核说明，不能自行判为错误或通过。

可在草稿汇总时附 `--review-node <复核节点> --review-record <run内复核JSON>`，提前检查同 run 已完成复核节点的身份、答题清单绑定和 Controller 哈希回执。缺少 `draft_evidence` 等必要绑定时先报错，不等到文档领取才暴露。此检查不验证全部版本差异或教材专业判断，不能取代后续 `v42_version_binding.py bind`。

如已绑定的独立复核记录实际含 `prebuild_sections`，可显式加 `--include-review-sections` 将其中允许的复核结论复制到草稿；题目、来源路径和其他锁定身份不能由该段覆盖，逐问原始要求必须与契约一致。复制内容保留为 `REVIEWER_CLAIMS_NOT_GATE_VERIFIED`，未提供的部分不自动补齐；仍必须运行 V4.2 Gate 和完整版本绑定。复核记录必须是同 run 已接受的原生复核产物并绑定各上游答题节点。

新计划将承担文档版本复核的节点标记为 `stage: v42_version_review`；工作包应明确要求复核记录 `prebuild_sections` 包含 `layers`、`independent_review`、`traceability`、`law_source_checks`、`textbook_checks`、`argumentation_bundles`、`source_material_checks`、`document_required_blocks`，以及适用的案例、派发和例外项，并在记录中提供同 run 的哈希绑定 `prebuild_context`（`preflight` 与 `markdown_source`）。客户端在该节点提交 complete 之前检查这些字段是否存在、逐问追踪条目的身份/原文字段与唯一性、每个锁定题目均有追踪记录，并复用预构建适配器的结构规则校验 required-blocks 与 Q10 例外形态；随后从绑定预检和源稿组装载荷，重跑当前注册的 V4.2 prebuild Gate。Controller 在处理 `complete` 前再次重算相同的预构建验收。若 Gate 有任何阻断项，Controller 拒绝复审 complete；只有 Gate 通过才记录复审完成。客户端与 Controller 同时检查真实 attempt 身份及上游复核绑定。缺失或不匹配时停止提交，不得虚构通过值。此规则不追溯未标记的旧节点，也不替代文档领取时的完整版本与专业检查。

`prebuild_sections.document_required_blocks` 的值必须是 V4.2 文档契约中的标准块名字符串数组，例如 `["bookbox", "statute"]`，无必需块时为 `[]`。它只描述生成目标需要哪些结构块；不得填入 `{"status":"PENDING_DOCX_NODE"}` 一类状态对象。待 DOCX 生成/渲染的状态应记录在对应文档验收字段中。适配器会拒绝对象项、重复项和未知块名，避免把状态对象误当 required-blocks 清单。

新 run 的 `v42_docx` 计划须使用 `criterion_id: v42-document-contract:v2` 与 `v42_document_contract.v2`，并精确声明 `DOCUMENT_RECOVERY_POLICY`：诊断后最多一轮答案修订；最终复审或 prebuild Gate 阻断后最多一轮修复并由不同 Agent 再复审；`REJECTED` 硬停止；耗尽后停止并保留证据；DOCX 阶段最多一轮文档/证据更正，锁定答案不变；同一注册校验器以非持久、不同步 Controller 的方式执行 preflight。通过报告绑定同一 validator SHA-256、run、phase 和 acceptance payload 哈希；v2 计划正式 Gate 落盘及 Controller 同步必须提供通过回执。计划须含修复前后的最终复审链，最后复审覆盖完整答案集。`required_blocks` 只允许 `bookbox`、`statute`，不需要任何块时为 `[]`。契约定义检查与有界恢复路线，不是 Gate 通过声明；真实预构建仍须逐项生成证据并运行 V4.2 Gate。

客户端提交计划修订时，对新增或修改的文档节点以及因上游节点修改而受影响的文档节点执行同样检查；文档契约自身变化也视为节点变化。精确旧命令重放仍交给 Controller 幂等处理。已有 run 重启及依赖链未改变的旧文档节点不追溯应用新约束；直接 Controller HTTP 调用仍不受客户端检查。

新计划将文档节点标记为 `stage: v42_docx`，其依赖须包含独立复审节点，复审节点又须依赖写作节点；两个已接受节点的原生 Agent ID 必须不同。`python -B scripts/v42_version_binding.py diff --run-dir <run> --reviewed-answer <file> --docx-source <file> --output <new-run-local-diff>` 生成确定性逐行差异，其中记录源和目标字节哈希、行区间和每处增删内容。已有输出不覆盖。

独立复审节点输出 `v42_version_review.v2` JSON，除原有版本绑定、完整变更复核和解释字段外，还须记录 `answer_quality_status`（`ACCEPTED`、`NEEDS_REVISION` 或 `REJECTED`）、`reported_issues` 和 `prebuild_gate_result`（`PASSED` 或 `BLOCKED`）。`status: ACCEPTED` 只表示复审报告本身完整并获 Controller 接受；`NEEDS_REVISION`/`BLOCKED` 进入唯一恢复轮，`REJECTED` 硬停止。DOCX 绑定器只接受最终答案质量 `ACCEPTED` 且 prebuild Gate `PASSED` 的最终复审记录。协调者在同 attempt 的 Controller 接受复审回执中记录 `note:version-review-sha256:<小写完整SHA-256>`，并将复审记录作为该节点产物；恢复复审必须由不同于首轮复审人的 Agent 执行。

`python -B scripts/v42_version_binding.py bind --run-dir <run> --controller-url <url> --token-file <file> --task-id <docx-node> --author-node-id <writer> --review-node-id <reviewer> --reviewed-answer <file> --docx-source <file> --diff-mapping <file> --review-record <file> --prebuild-gate <file> --prebuild-payload <file> --output <new-run-local-binding>` 读取认证 view，验证依赖、原生身份、复审回执与哈希。生成前 Gate 须绑定同一原始验收载荷和源稿、在 Controller checkpoint 中记录相同文件哈希并为 PASSED 或有效的 PASSED_WITH_EXCEPTION；客户端使用注册的 V4.2 验收器重新计算该载荷，BLOCKED 或重算不通过不得领取文档节点。领取文档节点和提交完成均须 `--v42-version-binding <binding>`。完成命令的 `result.v42_document_artifact` 须包含 V4.2 构建器返回的 DOCX `path`、`sha256`、`source_markdown_path`、`source_markdown_sha256`；DOCX 也须出现在 `result.artifact_paths`。

文档节点的载荷必须明确 `document_checks.word_requested: true`，并将 `markdown_source_path` 和哈希绑定到上述 DOCX 源稿；逐题论证验收包的 `answer.sha256` 必须是独立复审所锁定的完整答案稿哈希。逐题验收包可以引用同一完整答案文件并以各自片段定位，不能拿另一版本的答案通过 Gate。生成前通过不等于最终发布 Gate 通过。

文档领取桥接还检查 `law_source_checks` 与 `question_ids` 的逐题覆盖：每题至少有一条归属于该题的法源记录，未知题号拒绝。Q10 指定教材例外不豁免其已作答部分的法源要求。此检查只验证题号覆盖；逐小问覆盖、法条现行效力和依据是否支持观点仍需独立专业复核。该约束位于 V5.4 客户端，不改变 V4.2 权威门禁，也不能阻止绕过客户端的调用。

领取文档节点时，预构建载荷的验收层、逐问追踪、法源、教材、论证、材料和文档必需块必须与已接受的复审记录 `prebuild_sections` 逐项相同；载荷中存在的案例、派发或 Q10 例外等可选复审结论也必须对应。缺字段或内容改变均阻断，并须取得新的合法复审；单纯重算文件哈希或更新 Controller checkpoint 不能代替复审。该检查验证记录一致性，不能证明复审人实际阅读或专业结论正确。

文档领取桥接检查两本基础教材的结论与 L3 声明；在最终预构建载荷中，每条基础教材结论须为结构化值 `positive` 或 `not_found`，再由 V4.2 门禁检查相应的页图或检索证据。未知、未核验和其他自由文本结论可以在审查中如实记录，但不能用于领取文档节点；补充教材不受此双基础教材字段约束。注册后的 V4.2 直接门禁也要求基础教材使用这两种结构化结论；V5.4 另执行一致性和文件绑定检查。这些检查不能证明引文或专业判断正确。

教材结论为 `not_found` 时，`candidate_review_ref` 必须指向本 run 内非空候选检索复核文件，`candidate_review_sha256` 必须是该文件实际 SHA-256；所有教材的此类记录均适用。客户端在标记的复审节点提交 complete 前及文档领取前检查文件，复审记录和预构建载荷须包含相同字段及值。文件存在和哈希一致只能证明引用绑定，不能证明检索范围充分、确实不存在观点或复核者实际阅读。

AS-21 新格式书本框的可见字段按 `章节`、`页码`、`原文`、`观点`、`学理边界` 排列；框内另用一行不渲染的 `<!-- v42-book-source: {JSON} -->` 绑定来源，JSON 必须且只能包含 `author`、`book`、`reference_id`、`source_file`、`source_sha256`。来源文件和哈希必须真实匹配，参考文献节必须包含作者与书名。来源注释不进入 Word 和可见文本对账；原有旧格式仍支持。无页图或无法核验的引用不得因增加该注释而声称通过专业复审。

版本复审记录须包含 `bookbox_bindings` 数组：每个框恰好一项，含 DOCX 源稿中框起始行的一基行号 `source_line`，以及已复审证据的 `task_id`、`question_id`、`evidence_id`；无框时可为空。客户端将新旧格式各框的书名、章节、刊印页、原文、观点和来源哈希，与该题明确绑定的独立复审证据逐项比较，不匹配、缺项、重复或指向不存在的行均拒绝文档节点。旧格式缺少任一对账字段时也必须补齐，不会自动获得通过。此映射是复审者对题目归属的声明，程序不能独立判断归属是否正确或引用是否支持观点，仍须独立复审。

完成前客户端重新核验原 claim 的绑定回执、当前 attempt 身份、实际源稿与 DOCX 哈希，并复用注册的 V4.2 Markdown/DOCX 归一化文本对账。Controller 对服务端收到的直接 HTTP `complete` 也会从其 SQLite 持久命令和回执中定位当前 attempt 的原 claim 证据，重新打开绑定文件、校验哈希并重跑版本绑定与文本对账。此对账忽略空白差异，不证明版面、法源、教材或最终 Gate 已通过；实际渲染和专业验收仍独立进行。Controller 会在状态变更前重验，但不提供操作系统级文件锁定或隔离。

完成检查还要求源稿中的每个书本框分别对应实际 DOCX 的一个有边框及底纹的单格表格；相同内容的多个框也不能复用同一张表格。该结构检查不能取代 PDF 或 Word 实际视觉验收。

Windows 渲染可优先使用 LibreOffice 的 `soffice.com`，为本次任务指定独立 `-env:UserInstallation=file:///...`，等待进程退出后检查 PDF 实物，再用 `pdftoppm` 输出页面图。仅有进程退出码或转换提示不算成功；逐页视觉检查与专业验收仍须分别记录。

V4.2 最终验收通过 `pypdf` 解析渲染 PDF 并核对目检页数。执行环境必须已有可用的 `pypdf`；库不可用、PDF 无法解析或页数不一致时按未通过处理，不自动安装或降级为文件头检查。
# Claim 回读失败后的恢复

客户端只在回读为同一 run 的 `confirmed_sync`，且 revision 不低于 Controller 命令回执时将 `accepted_view` 标为 true；claim 和 agent-link 还须核对 attempt、lease、dispatch，agent-link 同时核对 Agent ID 与原命令。命令回执已收到但回读失败或身份不匹配时，客户端保存回执、输出 `accepted_view: false` 并返回非零；协调者必须停止后续派发并对账，不能把该状态当成命令未提交。Controller 拒绝后即使回读也失败，原 HTTP 错误仍保留在回执中。

客户端在发送通过检查的领取命令前，追加精确命令哈希与门禁结果。若提交后的 `/view` 不可用，应保留原命令文件，使用同一文件重放；只有 Controller 幂等回执与当前同步视图中的 run、节点及 attempt 身份一致，客户端才恢复该门禁记录。修改命令后不能复用原记录。若记录不可读、身份不一致或控制器无法核验，维持阻断并对账，不盲目重派。该恢复机制不会替代原生 Agent 状态核验。

对于标记的 V4.2 答题或文档节点，即使重放证明 Controller 已接受领取，若对应门禁记录不能从原命令哈希恢复，客户端仍返回非零并记录 `gate_recovery: NOT_VERIFIED`；`accepted_view` 只表示 Controller 视图与其回执一致，不等于门禁已恢复或允许派发。答题和文档完成回执分别记录为 `v42_answer_completion` 与 `v42_version_completion`。
