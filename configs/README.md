# 运行环境配置说明

| 配置来源 | 用途 | 与 UAT 关系 |
|-----------|------|----------------|
| [test.yaml](test.yaml) | 默认自动化（`pytest --env=test`） | 可通过 `TEST_WEB_*` 覆盖基址；字段与 UAT 同构便于对齐用例 |
| `test_env` + `TEST_WEB_*` | 测试环境的额外配置档（部分 pytest 入口支持）；不是新增业务环境，也未提交独立 YAML | 通过 `TEST_WEB_BASE_URL` / `TEST_WEB_API_BASE_URL` 配置测试端点；端点必须属于批准的测试环境且通过允许列表校验 |
| [uat.yaml](uat.yaml) | UAT（`pytest --env=uat`） | 验收环境 |

## ERP 账号管理

角色映射见 [accounts.yaml](accounts.yaml)，仅保存角色定义。私有值保存在未提交的根目录 .env 或 CI Secrets。每个前缀配套填写 `_USERNAME`、`_PASSWORD`。操作系统或 CI 注入的凭据按组优先，禁止用文件中的另一半补全。使用不同工作树时需独立注入，避免复制密钥。

| 角色 | TEST 前缀 | UAT 前缀 | 可兼容的角色名称 |
|---|---|---|---|
| 管理员 | TEST_ADMIN | UAT_ADMIN | admin |
| 组长 | TEST_LEADER | UAT_LEADER | team_leader、manager |
| 组员（业务员） | TEST_MEMBER | UAT_MEMBER | sales |

- TEST、UAT 普通功能分别优先 TEST_ADMIN 和 UAT_ADMIN。仅未指定角色且管理员两项均为空时兼容同环境旧默认凭据，缺一项时报错。历史别名只在同一环境生效，重复定义且不一致时拒绝登录。原有 assistant 和 procurement 保持独立。
- 旧 env_config.json 和示例文件不作为统一登录入口的账号来源，不要在多处维护密码。生产、数据库、邮件和 OpenAPI 不参与角色映射。
- 运行 `python tools/account_manager.py --check` 可离线检查配置，默认覆盖默认账号、管理员、组长和组员。`--all-roles` 额外检查助理、采购等全部声明的角色。用 `--env uat --role member` 可单查一个角色。环境级静态 API 参数缺失时列出具体变量，返回警告，不据此判定浏览器登录失败。退出码 0 表示所查配置完整，1 表示缺配置或有提示，2 表示冲突或非法配置。自检不登录，不证明权限。
- 角色会话使用对应前缀的 `_TOKEN` 和 `_CLIENTID`，缺少时走浏览器登录。加密口令使用同一角色前缀的 `_ENCRYPTED_LOGIN_PASSWORD`。不复用其他角色的加密口令。环境级 API 客户端参数使用 TEST_CLIENTID、TEST_ENCRYPT_KEY 或 UAT_CLIENTID、UAT_ENCRYPT_KEY。
- 独立工作树可运行 `python tools/account_manager.py --check --env-file "D:\Working\test_erp\.env"`。自检显示实际路径、文件状态及配置来源。显式文件缺失或所查变量存在不同的运行时覆盖值时返回 2，不打印值。该参数仅用于离线自检，不给登录进程注入凭据。
- 获准执行时，`tools/auto_login.py` 支持 `--env uat --role leader`，`--method browser` 强制浏览器登录，`--method api` 仅直接登录，`--method auto` 遵循回归会话的认证顺序。每个 API 角色使用独立客户端。
- 修改账号后重启测试进程。同一任务的不同角色使用独立浏览器上下文，管理员对照会话须明确绑定 admin。

## 数据隔离与功能一致性

- **功能配置**：`test` 和 `uat` 使用各自的 YAML；`test_env` 在没有独立 YAML 时由环境变量构造，并非第三套 YAML。
- **数据隔离**：取决于实际部署的主机、数据库和租户；配置档名称或不同 URL 本身不能证明数据隔离。
- **访问验证**：在本地配置 `.env`（参考仓库根目录 `.env.example`）后，使用 pytest 的 `--env` 选择配置环境：

```bash
pytest --env=test_env --collect-only
```

`test_env` 没有独立的已提交 YAML 时，由 `ConfigManager` 根据 `TEST_WEB_*` 环境变量构造配置；其默认允许的源与 `test` 相同，但配置和凭据来源不一定相同，不能视为完全等价。正式回归命令只接受 `test`、`uat`；执行真实用例前必须确认网页/API 端点属于批准的测试环境。

## Customer OpenAPI 本地凭证（可选）

- 单账户：复制 [customer_openapi.local.example.env](customer_openapi.local.example.env) 为 `customer_openapi.local.env`（已 gitignore），填写 `OPENAPI_APP_KEY` / `OPENAPI_APP_SECRET`。
- 多账户：复制 [customer_openapi.accounts.example.json](customer_openapi.accounts.example.json) 为 `customer_openapi.accounts.local.json`（`configs/*.json` 默认忽略，勿提交）。
- OpenAPI 凭证由对应的 API 客户端按需读取；相关比较和回归报告统一写入 `.runtime/reports/`（已 gitignore）。

回归会话内默认构造的客户端和页面沿用当前环境，嵌套退出或异常后恢复外层。会话外默认按 TEST_ENV，跨线程使用时显式传配置。账号自检按角色别名列出文件及进程来源变量，冲突时核对整组配置。直接 API 登录只接受启用加密的 ENCRYPTED_LOGIN_PASSWORD，拒绝明文 password 参数。--method api 缺载荷时预检失败，--method auto 无可复用令牌且缺直接登录条件时使用浏览器。

LoginService 创建时绑定有效角色，退出上下文、嵌套其他角色或变更进程角色均不改变已有实例。换角色请新建实例。显式切换环境会清除旧令牌，显式角色沿用，隐式默认按目标环境重新选择。凭据缓存按环境、角色及是否隐式分开。离线自检独立读取指定来源，同一前缀的 USERNAME、PASSWORD、TOKEN、ENCRYPTED_LOGIN_PASSWORD 按整组覆盖。旧 TEST 默认账号只作后备，与 TEST_ADMIN 并存时提示选择结果，不按别名冲突阻断。

账号自检以实际选中的账号前缀为准。不同别名下的 TOKEN 和 ENCRYPTED_LOGIN_PASSWORD 不自动拼接。未生效或冲突的认证参数返回 2，提示变量名与目标前缀，核实身份后再调整。别名重复且值一致时返回 1。该检查不阻止使用完整账号单独执行浏览器登录。

日常 UI 登录自检使用 `python tools/account_manager.py --check --mode browser`，只核对账号配置及影响账号的冲突。直接 API 登录使用 `--mode api`，另查环境参数、加密开关和选中前缀的加密载荷。默认 `--mode full` 还检查 Token 冲突和重复。无账号时别名下同值 Token 或加密载荷提示重复，不能据此判定可登录。完整检查缺直接 API 条件返回 1，配置冲突返回 2。所有模式只检查配置，不发起登录。

离线自检可省略 `--check`。用 `--role default` 查看本次运行将选择的角色，摘要同时列出环境默认角色。未显式传角色时，配置文件和进程中的 ERP_ACCOUNT_ROLE、WEEKLY_REPORT_ROLE、SALES_VOLUME_ROLE 均参与选择，同名键优先进程值，不同声明归一化后冲突时退出 2。单独指定角色只检查该角色。浏览器模式将导致账号丢失的高级变量单列为覆盖原因。

角色名称、别名和中文名在 `accounts.yaml` 维护。角色与别名忽略大小写及首尾空格，规范化后必须唯一。defaults.test 和 defaults.uat 必须指向已定义的规范角色，display_names 按规范角色给出中文名。进程初始化阶段才调用 load_local，运行中使用独立配置字典做离线检查。完整读取带引号的多行值，不展开变量引用。格式错误只提示行号，不展示原文。
