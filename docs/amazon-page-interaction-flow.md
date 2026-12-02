# Amazon 页面点击流程与等待时间

本文记录 Playwright 扫描线上 Amazon 商品页时的行为。直接编辑 Mermaid 源码可修改图。本页采用 2026-12-02 的扫描器配置。

## 主流程泳道图

按编号阅读。第 05、06 步仅在遇到中转页时执行。红色节点表示本次浏览器扫描返回技术故障。

```mermaid
%%{init: {"block": {"padding": 18}}}%%
block-beta
    columns 4
    L1["应用层"] L2["扫描器"] L3["Playwright / Amazon"] L4["证据与判定"]
    A1(["01 发起单商品扫描"]) S1["02 按站点取默认邮编"] P1["03 打开原商品链接<br/>等 DOMContentLoaded"] space
    F1["缺站点：技术故障"] S2["04 同时等按钮或商品标题<br/>共用最多 10 秒"] P2["05 点击，最多 10 秒<br/>等按钮消失，最多 10 秒"] space
    space U1["仅标题可见，或两者均超时<br/>沿用当前页面"] P3["06 首页先处理 Cookie，再重开<br/>最多处理两轮中转"] F2["仍停在中转页<br/>保留诊断，返回技术故障"]
    F3["标题未就绪<br/>保留诊断，返回技术故障"] S3["08 确认详情页已就绪"] P4["07 先查 Cookie，等标题挂载<br/>最多 10 秒，再查 Cookie"] space
    F4["配送失败<br/>保留诊断，返回技术故障"] S4["10 页头邮编匹配校验"] P5["09 在商品页设置配送地并读回<br/>默认总预算 20 秒"] space
    space space P6["11 再等标题可见<br/>最多 10 秒"] E1["12 检查 DOM，截整页与 ROI<br/>结合 OCR 判定"]
    space space space A2(["13 返回扫描结果"])
    A1 --- S1
    S1 -- "取得邮编" --- P1
    S1 --- F1
    P1 --- S2
    S2 -- "按钮可见" --- P2
    S2 --- U1
    P2 --- P3
    P3 --- F2
    P3 --- P4
    U1 --- P4
    P4 --- S3
    S3 --- F3
    S3 --- P5
    P5 --- S4
    S4 -- "失败" --- F4
    S4 -- "通过" --- P6
    P6 --- E1
    E1 --- A2
    classDef lane fill:#e1eaf2,stroke:#60819d,color:#142937
    classDef ok fill:#dff4e7,stroke:#27824f,color:#142c20
    classDef fail fill:#fde9e7,stroke:#bb5148,color:#421c18
    class L1,L2,L3,L4 lane
    class A2 ok
    class F1,F2,F3,F4 fail
```

只有 Amazon 商品需要配送设置。其他平台按自身页面配置继续扫描。扫描只读取加购按钮的状态和证据，从不点击实际加购按钮。

## 时序图一 · 继续购物、重开链接与 Cookie

```mermaid
sequenceDiagram
    participant S as 扫描器
    participant B as Playwright
    participant A as Amazon 页面
    S->>B: 打开原商品 URL，默认最多 30 秒
    B->>A: 导航
    A-->>B: DOMContentLoaded
    loop 最多处理两轮中转
        S->>B: 同时等继续购物按钮或商品标题可见，共用最多 10 秒
        alt 仅标题可见，或两者均未出现
            B-->>S: 沿用当前页面并结束中转处理
        else 按钮可见，包括两者同时可见
            S->>B: 等按钮可操作并执行点击，最多 10 秒
            B->>A: 点击继续购物
            S->>B: 等按钮隐藏或移除，最多 10 秒
            alt 点击失败或按钮一直可见
                B-->>S: 保留诊断并结束本次扫描
            else 按钮消失
                opt 落在同站首页且配置了拒绝按钮
                    S->>B: 等拒绝按钮可见 6 秒，点击 5 秒，等隐藏 5 秒
                    B->>A: 按钮出现时拒绝 Cookie
                end
                S->>B: 同一会话重开原商品 URL
                A-->>B: DOMContentLoaded
            end
        end
    end
    opt 已完成两轮重开
        S->>B: 最后再探测按钮或商品标题，共用最多 10 秒
        B-->>S: 若再次出现，保留诊断并结束本次扫描
    end
    opt 中转处理正常结束
        S->>B: 检查 Cookie，再等商品标题挂载，标题最多等 10 秒
        B-->>S: 标题已挂载
        S->>B: 商品页就绪后再次检查 Cookie
    end
```

- **按钮和商品标题共用最多 10 秒的探测窗口。** 仅商品标题可见时，立即进入现有 Cookie 和页面就绪检查。按钮可见时优先处理中转。两者都没出现时，探测等满后仍按现有顺序处理 Cookie 和检查页面就绪。点击完成与点击后的按钮消失各自最多等 10 秒，按钮一隐藏或移除就检查落点。
- 各站共用一组选择器。候选文案包括德语 `Weiter shoppen`、西语 `Seguir comprando`。所有语言合用一个可见等待窗口。来到首页的判定要求协议一致、主机名去掉可选的 `www.` 后一致，且路径为空或是 `/`。
- `DOMContentLoaded` 是初始 DOM 加载事件。Cookie、标题和配送弹窗各自有条件等待。重开遇到已知导航中断时，会最多等 5 秒让当前导航稳定，再尝试重开一次。
- 拒绝 Cookie 的主控件是 `#sp-cc-rejectall-link`。拒绝按钮未出现，或等待其隐藏超时，会记录诊断后继续。拒绝按钮的实际点击抛错时，当前扫描返回 `READY_SELECTOR_FAILED`。

## 时序图二 · 配送弹窗、提交与页头读回

```mermaid
sequenceDiagram
    participant S as 扫描器
    participant H as 商品页头
    participant D as 配送弹窗
    participant E as 证据采集
    Note over S,D: 配送阶段默认总预算 20 秒，各步骤共享
    S->>H: 记录当前配送文案并拍诊断图
    S->>H: 点击配送入口，最多 10 秒
    H->>D: 打开弹窗并渲染控件
    S->>D: 等邮编框可见，最多 8 秒
    D-->>S: 返回输入框当前值
    opt 输入框当前值与目标不同
        S->>D: 尝试点击并清空旧值，然后逐字输入
        D-->>S: 返回输入框实际值
    end
    alt 输入框值不匹配
        S-->>S: 保存配送失败诊断并结束
    else 输入框值匹配
        opt 有可见提交控件
            S->>D: 点击提交，最多 8 秒
        end
        S->>D: 等最终确认主控件，最多 6 秒
        alt 有可见确认控件
            S->>D: 点击最终确认，最多 8 秒
        else 未找到最终确认控件
            S-->>S: 已提交则继续，两类控件均未点则失败
        end
        opt 已完成至少一步提交或确认
            S->>D: 尽力关闭残留弹窗
            S->>H: 等配送栏可见最多 5 秒，读文本最多 2 秒
            H-->>S: 返回当前页头的实际配送文案
            alt 文案邮编匹配目标
                S->>H: 取证前再等商品标题可见，最多 10 秒
                S->>E: 开始 DOM 检查、截图和判定
            else 邮编校验失败
                S-->>S: 保存配送失败诊断并结束
            end
        end
    end
```

- 平台配置通常使用 `#nav-global-location-popover-link` 打开配送弹窗，用 `#GLUXZipUpdateInput` 定位输入框，并以 `#glow-ingress-block` 读回页头。输入和确认兼容多语言控件，例如德语 `Fertig`、西语 `Listo`。
- 输入框的读值用于确认已正确写入。最后放行以更新后页头的实际文案为准，邮编按规范化规则匹配，例如英国站的 `SW1A 1AA` 和 `SW1A1AA` 等价。站点决定目标邮编，例如 DE 用 `10115`、ES 用 `28001`。
- 找不到输入框、没有可用提交或确认控件、配送超时或页头不匹配时，返回 `DELIVERY_REGION_UNVERIFIED`，尽力保存配送诊断截图并收尾。

## 等待参数速查

多数页面操作还受通用操作上限约束。各步骤的上限不能加起来当作配送流程的总预算。

| 操作 | 等待上限或固定时长 |
| --- | --- |
| 首次打开或重开商品 URL | 每次导航默认 30 秒，等 `DOMContentLoaded` |
| 重开遇到已知导航中断 | 等当前导航稳定最多 5 秒，再重开一次 |
| 中转页探测 | 按钮和商品标题共用最多 10 秒，重开后同样检查 |
| 继续购物点击 | 执行点击与等待按钮消失各最多 10 秒 |
| Cookie | 等可见 6 秒，点击 5 秒，等隐藏 5 秒 |
| 商品页就绪 | 每个必需控件挂载最多 10 秒。配送后取证前再等必需控件可见，最多 10 秒 |
| 打开配送弹窗及定位输入框 | 入口点击最多 10 秒，定位输入框最多 8 秒，主选择器每轮 100 毫秒 |
| 改写邮编 | 点击和清空各最多 5 秒，逐字输入最多 8 秒，字符间隔固定 60 毫秒 |
| 提交和最后确认 | 提交点击 8 秒，主确认控件可见 6 秒，确认点击 8 秒 |
| 收尾关闭弹窗 | 单个候选点击最多 3 秒，点击成功后固定等 800 毫秒，按 Escape 兜底后固定等 400 毫秒 |
| 读回页头配送栏 | 等可见最多 5 秒、读取文本最多 2 秒 |
| 配送总预算 | 默认 20 秒，超时后走失败诊断 |
| 故障截图、控件局部截图 | 就绪失败截图 3 秒、配送失败截图最多 5 秒、控件局部截图最多 3 秒 |

## 技术故障和重试

| 现象 | 当前处理 |
| --- | --- |
| 首次导航失败 | 超时报 `NAVIGATION_TIMEOUT`，其他导航异常报 `NAVIGATION_FAILED` |
| 中转按钮未消失、处理两轮后再次出现、详情标题未就绪 | 报 `READY_SELECTOR_MISSING`，尽力保存截图。应用层直接结束该商品扫描 |
| 中转按钮点击抛错、重开原链接失败 | 报 `READY_SELECTOR_FAILED`，按应用层策略重试 |
| 无法确定站点默认邮编 | 开浏览器前报 `POSTAL_CODE_REQUIRED` |
| 配送后读回失败 | 报 `DELIVERY_REGION_UNVERIFIED`，保留 `delivery_failed.png` 等配送诊断证据 |
| 整页截图下半部分空白、ROI 裁剪异常或 ROI 空白 | 在同一页面再尝试采证一次，仍失败时按证据错误码返回 |

中转页重现最多在同一浏览器会话里再处理一次。整轮重试由应用层负责，常规单商品扫描默认最多 3 次尝试，默认退避 0 秒。健康或库存风险结果直接返回。

## 实现依据

- [Playwright 扫描器](../app/monitoring/adapters/playwright_scanner.py)
- [Amazon 控件与就绪配置](../app/platforms/ecommerce/amazon.yaml)
- [站点与默认邮编](../app/monitoring/config/markets.py)
- [单商品用例](../app/monitoring/application/scan_product.py)与[技术故障重试策略](../app/monitoring/application/retry_policy.py)
