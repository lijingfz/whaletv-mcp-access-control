# 控制台手工步骤

`make deploy` 之外必须在控制台完成的操作。所有待填值都在 `outputs/` 中，不需要手抄。

## A. IAM Identity Center：SAML 应用（identity-center 模式，一次）

> 为什么手工：`sso-admin` API 和 CloudFormation 都不能配置自定义 SAML 应用的 ACS / Audience / 属性映射。

1. 第一次 `make deploy` 完成后打开 `outputs/idc-saml-app.md`。
2. Identity Center 控制台 → **Applications** → **Add application** → **I have an application I want to set up** → **SAML 2.0** → Next。
3. Display name：`whaletv-mcp-cognito`。
4. **Application metadata** 选 *Manually type your metadata values*：
   - Application ACS URL = `SamlAcsUrl`
   - Application SAML audience = `SamlAudience`
5. Submit。
6. 应用详情页 → **Actions → Edit attribute mapping**：
   - `Subject` → `${user:subject}`，格式 `persistent`（注意是 `subject`，不是 `subjectId`；写错时 Identity Center 报 "Bad input"）
   - 新增 `email` → `${user:email}`，格式 `unspecified`
   - Save changes。
7. 复制应用详情页顶部的 **Application ARN**。
8. 写入 `.env`：

   ```
   IDC_SAML_APP_ARN=arn:aws:sso::<account>:application/ssoins-.../apl-...
   IDC_SAML_METADATA_URL=
   IDC_DEMO_ASSIGNMENTS=lijing=mcp-admin,jing=mcp-sales-analyst,lijingfz=mcp-support
   ```

   `IDC_SAML_METADATA_URL` 留空即可：`make deploy` 按
   `https://portal.sso.<region>.amazonaws.com/saml/metadata/base64("<account>_ins-<app-id>")`
   推导并实际拉取校验。想手工填：应用详情页 **Actions → Edit configuration** → **IAM Identity Center metadata** 区块 →
   **IAM Identity Center SAML metadata file** 旁的 *Download* 链接，右键复制链接地址。

9. 再次 `make deploy`。这次 CDK 给 Cognito 加上 SAML IdP、把两个 App Client 切成只允许 Identity Center 登录；`postdeploy` 把 `mcp-*` 组分配到该应用并加入演示用户。

验证：浏览器打开 `outputs/deploy-outputs.json` 里的 `AuthorizeUrl` 加上
`?client_id=<KiroClientId>&response_type=code&scope=openid+email+whaletv-mcp/query&redirect_uri=http://localhost:7778/oauth/callback`，
应直接跳到 Identity Center 登录页。

## B. Kiro：企业 MCP 注册表 URL（L0，一次）

> 前提：Kiro Pro，用户通过 Identity Center 登录。Builder ID 登录的用户不受治理。

1. Kiro 控制台（Kiro 管理页面）→ **Settings** → **Shared settings**。
2. 确认 **Model Context Protocol (MCP)** 为 On。
3. **MCP Registry URL** → Edit → 填入 `outputs/deploy-outputs.json` 的 `RegistryUrl`（CloudFront HTTPS 地址）→ Save。
4. 生效后，受该配置档管理的 Kiro 客户端：MCP 面板出现 `whaletv-ecommerce-db`，选中即安装；用户手写的其它服务器被隐藏。
5. 让新用户使用 Kiro：Identity Center → Applications → Kiro 对应的应用（本账户为 `QDefaultProfile`）→ Assign users。

Kiro 每 24 小时拉一次注册表；演示前重启 Kiro 可立即生效。

**Kiro CLI 跑在远程主机（EC2）上时**：MCP 登录的回调地址是 `http://localhost:7778/oauth/callback`，由 Kiro 在它所在的主机上监听。
浏览器在你的笔记本上，回调会打到笔记本自己的 7778 端口而失败（页面显示无法访问 localhost，Kiro 日志出现
`mcp.resetServer.responseCeilingExpired`）。登录前在笔记本上开一个端口转发：

```
ssh -N -L 7778:localhost:7778 -i <key.pem> ubuntu@<EC2 公网 IP>
```

或在 VS Code Remote-SSH 的 Ports 面板转发 7778。然后在 Kiro 里 `/mcp` → 选中服务器 → `Ctrl+A` 重新登录。
建议用浏览器无痕窗口，避免沿用已登录的其它 Identity Center 用户。

## C. AWS Quick：MCP 连接器（L0 + 接入，一次）

> 前提：Quick Enterprise 版。创建者需是 Quick 管理员（本账户 `lijing`）。

1. 打开 `outputs/quick-connector.md`。
2. Quick 控制台 → **Customize** → **Connectors** → **Create** → **Cloud connector** → 搜索 **Model Context Protocol (MCP)**。
3. 填写：Name、MCP server endpoint = `McpUrl`、Connection type = Public network、Auth server connection type = Public network → Next。
4. 认证方式选 **User authentication (OAuth)**（不要选 Service authentication，否则所有用户共用一个身份，L2 无法区分）：
   Client ID / Client Secret / Authorization URL / Token URL 按文件填写。Quick 的回调地址
   `https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback` 已预先写入 Cognito。
5. **Create and continue** → 浏览器弹出 Cognito / Identity Center 登录（用管理员身份）→ 发现 4 个工具 → Publish。
6. 复制连接器 ID（详情页 URL 中的 UUID），执行：

   ```
   make share-quick CONNECTOR_ID=<uuid>
   ```

   这会把连接器以 Viewer 权限共享给 `mcp-admin`、`mcp-sales-analyst`、`mcp-support` 三个组。不在这三个组的用户在 Connectors 列表和聊天中都看不到它。

7. 可选：Manage Quick → Permissions → Custom permissions → 创建一个禁止 **Create connectors** 的权限档，分配给普通用户，防止他们自建指向同一 URL 的连接器。

## D. 让演示用户能登录 Quick（计费提示）

Identity Center 用户首次登录 Quick 时需要在 `Quick-AdminPro` / `Quick-AuthorPro` / `Quick-ReaderPro` 之一（这些组已分配到 Quick 应用）。
把 `jing`、`lijingfz` 加入 `Quick-ReaderPro` 即可；首次登录会开通 Reader Pro 席位并开始计费。演示结束后从组中移除，并执行 `make remove-demo-users` 移出 `mcp-*` 组。

## 删除时的手工项

`make destroy` 不会（也不能）删除：Identity Center 的 SAML 应用、Kiro 控制台里的注册表 URL 设置、Quick 里的连接器。按需手工清理。
