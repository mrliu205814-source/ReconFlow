# ReconFlow · 机构与任务管理平台

一个管理机构资料、业务权限和查询任务的本地演示项目。可以从机构档案出发，查看谁有权限修改配置，预览任务使用的输入，并追溯操作记录。

**Python 3.12 · aiohttp · SQLite · JavaScript**

![机构中心展示三家虚构机构](docs/institutions.png)

## 快速体验

在项目根目录打开 PowerShell。首次安装依赖需要访问 Python 软件包源，运行演示无需申请 API Key。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-uic.txt
.\.venv\Scripts\python.exe -B run_demo.py
```

打开 [本地演示](http://127.0.0.1:18731/uic/)，首次使用时自行创建管理员账号，再登录。若端口已占用，可在启动命令后加 `--port 18732`。按 Ctrl+C 停止服务。

- **机构中心**　选择“示例机构甲”，查看机构档案、模块配置和授权状态。新增一家虚构机构，试用列表筛选。
- **用户管理**　四个示例负责人分别负责部分业务模块。管理员可查看权限分配。示例账号的初始密码随机生成，演示无需登录这些账号。
- **任务中心**　查看任务配置和预览流程。演示入口使用本地模拟结果，不需要真实平台凭据。
- **API 文档**　浏览九份接口指南。示例地址为占位域名，演示入口不对外提供集成服务。

本地状态保存在 `.local/`，重启后可继续使用。请仅使用虚构信息，并为演示账号设置独立密码。不要把运行目录、数据库或浏览器会话文件发给他人。

## 架构与代码导航

```mermaid
flowchart LR
    UI["浏览器 · 机构与任务"] --> API["aiohttp 路由"]
    API --> Auth["身份与模块授权"]
    Auth --> Org["机构与配置变更"]
    Auth --> Task["预览与任务记录"]
    Org --> DB[("SQLite")]
    Task --> DB
    Task --> Fake["本地模拟器"]
    Fake --> Task
```

| 设计问题 | 代码入口 |
| --- | --- |
| 账号如何关联模块权限 | [用户与权限](Search_spider/app/uic/service.py) · [模块负责人校验](Search_spider/app/uic/module_status_service.py) |
| 如何追踪机构配置变更 | [机构服务](Search_spider/app/uic/institution_service.py) · [配置变更](Search_spider/app/uic/configuration_change_service.py) |
| 如何把任务预览与执行分开 | [预览服务](Search_spider/app/uic/task_preview_service.py) · [任务服务](Search_spider/app/uic/task_service.py) |
| 如何在无外部凭据的环境下复现任务结果 | [演示入口](run_demo.py) · [模拟执行](Search_spider/app/uic/simulated_collection.py) |
| 如何组织数据读写和后台工作 | [本地存储](Search_spider/app/uic/repository.py) · [任务中心后台读写](Search_spider/app/uic/task_center_work.py) |

更多实现细节见[技术说明](docs/architecture.md)。

## 本地验证

```powershell
.\.venv\Scripts\python.exe -B check_demo.py
.\.venv\Scripts\python.exe -B check_release.py
```

第一条命令会用临时目录和随机本机端口验证初始化、权限、静态资源、机构读写、接口指南、模拟执行和会话失效。第二条检查项目文本、文件类型、凭据模式、默认账号和已审核截图。检查脚本只输出规则和位置。

已安装 Node.js 时，可单独验证前端授权状态与编辑逻辑。

```powershell
node --test Search_spider/test/test_uic_authorization_status.js
```

## 演示边界与后续开发

本项目包含前后端、数据结构与模拟执行所需的依赖。真实采集器、部署环境、生产配置和历史业务数据不在项目中。请通过 `run_demo.py` 启动，仅供本机体验。外部集成、自动调度、远程刷新、对外投递和通知后台作业均保持关闭。

后续在独立 Git 仓库中开发时，可运行 `python -B check_release.py --staged` 复查整个暂存区。工作树检查跳过本地运行目录和虚拟环境，暂存区检查会拒绝这些路径。两种检查都不检查历史提交。发布前仍需人工审阅变更、账号、域名和图片，避免在提交说明中出现内部信息。
