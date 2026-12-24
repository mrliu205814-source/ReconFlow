# ReconFlow 技术说明

## 1. 组织与授权

平台以机构为资料主体，以模块为业务授权单位。管理员管理账号和权限。普通用户通过分配的模块参与业务。选择默认负责人时，服务会读取当前账号并检查对应模块的写权限，因此即使配置里留有旧映射，失效账号也无法直接接手。

[服务目录](../Search_spider/app/uic/service_catalog.py)集中定义模块。演示环境在首次创建管理员时同步建立四个普通账号，并将 11 个模块分配给这些示例角色。账号创建使用同一数据库事务，失败时一并回滚。测试逐个验证负责人可解析，并且没有管理员权限。

## 2. 预览与执行

```mermaid
sequenceDiagram
    participant U as 操作人
    participant A as API
    participant P as 任务预览
    participant T as 任务服务
    participant M as 本地模拟器
    U->>A: 提交机构与模块选择
    A->>P: 解析配置和输入
    P-->>U: 展示待执行内容
    U->>A: 确认任务
    A->>T: 校验身份与任务参数
    T->>M: 传入本地任务输入
    M-->>T: 返回模拟的平台状态与数量
    T-->>U: 返回任务结果
```

[模拟执行器](../Search_spider/app/uic/simulated_collection.py)复用请求规范化和任务拆分逻辑。平台结果由进程内适配器构造，并显式标记为模拟数据。自测会运行一个虚构样例，以验证输入能被拆分并返回成功的模拟结果。真实平台访问、外部回执和吞吐量不属于该测试的覆盖范围。

## 3. 数据和运行边界

- [SQLite 存储](../Search_spider/app/uic/repository.py)在首次启动时创建表结构。嵌套事务使用保存点，便于将多个服务操作组合成一次完整提交。
- 前端与 API 由同一本地进程提供。演示入口绑定回环地址，限制跨来源请求，启动前清理继承的集成环境变量。
- 演示入口会阻止常见 Python 网络连接和外部进程调用。该措施用于降低误接入的风险，不能代替操作系统隔离。不要导入真实文件、填写真实账号或把服务暴露给公网。
- [调度器](../Search_spider/app/uic/scheduler_runtime.py)和 [MariaDB 存储适配器](../Search_spider/app/uic/mariadb_repository.py)可供阅读。演示使用 SQLite，不执行真实调度，也不连接数据库服务器。

## 4. 推荐的代码走读顺序

1. 从 [check_demo.py](../check_demo.py) 观察一个新环境如何建号、分配模块、读取机构和注销会话。
2. 进入 [API 路由](../Search_spider/app/uic/api.py)，找到对应处理函数，跟踪身份校验和仓储调用。
3. 阅读 [任务预览](../Search_spider/app/uic/task_preview_service.py)与[模拟输入处理](../Search_spider/app/realtime_api.py)，核对哪些字段来自机构、用户和任务选择。
4. 迭代时先补充一个可重复的虚构用例，再运行接口自测、前端测试和提交前检查。
