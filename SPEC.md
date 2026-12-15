# Thego 材料库导入规格（分发版节选）

## 3. 导入格式与数据源

### 3.1 常数 CSV 兼容

继续接受现有 UTF-8 模板及可选 BOM，保留列映射、单文件 1 MiB 和 1,000 行的现有限制。旧模板一行一种材料，不要求新增 ID、温度、模型或力学列。

```csv
name,category,kind,k_W_mK,rho_kg_m3,cp_J_kgK,source,viscosity_Pa_s
固定固体示例,金属,solid,200,2700,900,测试,
固定液体示例,冷却液,fluid,0.6,1000,4200,测试,0.001
```

保留 `rho_g_cm3`、`cp_kJ_kgK` 的单位转换和已有附加列。STEP 内的 Import material CSV 继续按 CFD 区域填写当前设置，独立于全局材料库导入。

<a id="csv-examples"></a>

### 3.2 CSV v2 与联表示例

支持单份常数宽表、分文件组合导入或 包含下列 CSV 的 material_library.zip。新建多表材料用 `materials.csv` 定义身份，其他表均可选。只上传属性表或公式表时，须在预览中明确关联目标材料版本或补全新材料基本信息。文件内的 `material_id` 是关联键，不授权覆盖本地同 ID 的材料。以下数值仅用于软件测试。

**materials.csv**　每个材料一行。空字段代表未在本表提供。宽表沿用原有列，可增加力学量。CTE 需标明定义，割线系数还需给出基准温度。

```csv
material_id,name,kind,k_W_mK,rho_kg_m3,cp_J_kgK,E_GPa,nu,cte_ppm_K,cte_basis,cte_ref_K
al-demo,铝示例,solid,200,2700,900,70,0.33,23,secant,300
cu-demo,铜示例,solid,,8900,,,0.34,17,secant,300
liq-demo,冷却液示例,fluid,0.6,,,,,,,
```

**properties.csv**　每行一个测点，按材料与属性分组。普通温度表的 `fraction` 留空。复合等效数据填写 0–1 的 Vd。各属性可有不同测点数。冷却液 μ 也可按相同格式填写 `mu` 和 `Pa*s`。

```csv
material_id,property,T_K,fraction,value,unit
cu-demo,k,300,,400,W/(m*K)
cu-demo,k,400,,380,W/(m*K)
cu-demo,E,300,,110,GPa
cu-demo,E,400,,105,GPa
liq-demo,rho,290,,1000,kg/m^3
liq-demo,rho,370,,960,kg/m^3
liq-demo,cp,290,,4200,J/(kg*K)
liq-demo,cp,330,,4220,J/(kg*K)
liq-demo,cp,370,,4260,J/(kg*K)
```

**correlations.csv**　每行一条公式。系数与输出单位对应，未使用的系数留空。以下冷却液保留固定 k、离散 ρ 和 Cp，以及 μ 的经验式。

```csv
material_id,property,model,Tref_K,Tmin_K,Tmax_K,a0,a1,a2,a3,unit
cu-demo,cp,polynomial,300,300,400,380,0.2,,,J/(kg*K)
liq-demo,mu,exponential,,290,370,0.00001,1400,,,Pa*s
```

| 可选文件 | 最小字段 | 约定 |
| --- | --- | --- |
| `plasticity.csv` | `material_id,T_K,fraction,plastic_strain,yield_MPa` | 同一状态的累积等效塑性应变从 0 严格递增，屈服应力为正且不递减。与温度、配比无关时相应轴留空。 |
| `composites.csv` | `material_id,matrix_id,filler_id,model,d_um,R_dc,porosity_max` | 明确解析基体与填料版本。按模型检查必需项，禁止缺失或循环引用。实测等效表通过复合材料 ID 关联。 |
| `sources.csv` | `material_id,property,source,revision,method` | 属性留空表示整卡来源。允许逐属性补充单位依据、测量条件和拟合信息。 |

### 3.3 预览、校验和提交

- 预览按材料归组，逐项显示来源文件、行列、原单位、换算后数值、模型、有效范围和曲线。明确区分 `nu` 泊松比、`nu_kin` 运动黏度和 `mu` 动力黏度。宽表 `viscosity_Pa_s` 映射到 `mu`。温度列可明确映射 °C → K，温差和公式系数按各自定义转换。
- 旧宽表同文件重名报错。长表允许同一材料多行，拒绝重复坐标、未知关联键及不一致单位。常数、表、公式同时定义同一属性时，先列出冲突，要求选择有效定义或拆成不同版本。禁止按文件次序覆盖。未映射的非空列须明确映射或确认忽略，尤其是温度和力学列。
- 库内重名保留“跳过 / 新版本”选择。预览不写库，确认绑定文件内容摘要、列映射、单位、冲突决策和目标版本。任一变化均须重审。单次确认原子提交，失败不留半张卡或孤立引用。ZIP 仅接收约定文件，校验路径、重复条目、解压大小与行数。输出成功、跳过及失败清单。
- Thereg 只读导入已审批且有效的精确版本，核对 registry、ref、hash。沿用 `density → rho`、`viscosity → mu`、面内与厚度方向映射，补齐 E、ν、CTE、屈服强度等。保留原始定义和测量方法，未知轴、单位、方向或 CTE 基准须补充说明后才可用于对应求解。来源数据和快照均不得包含连接密钥。

