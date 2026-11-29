# Inside the Apple M6 Neural Engine (Part 2): Microarchitecture, On-Chip SRAM, and Dual-Engine Partitioning

In Part 1, we benchmarked the M6 Neural Engine's convolution throughput, hardware Winograd and sparsity acceleration, weight and activation memory bandwidth, and real-world application performance. Along the way, several intriguing behaviors emerged: weight-only INT8 quantization (W8) does not increase peak compute throughput; small spatial dimensions sharply reduce MAC utilization; a deep convolution chain with 16 MB intermediate tensors shows no latency cliff past the on-chip cache limit; and dual-engine execution occasionally suffers throughput drops or even zero speedup on certain tensor widths and weight-streaming layers.

Understanding the hardware roots of these phenomena requires looking inside the accelerator. Following the flow of **"Overall Organization & Frontend → Compute Cores → On-Chip SRAM → Dual-Engine Partitioning,"** Part 2 dissects the internal microarchitecture of the M6 ANE.

---

## Overall Organization and Instructionless Frontend

From the M1 (A14) through the M5, Apple's mainstream chips kept a single 16-core ANE engine (with Ultra chips gaining two engines by fusing two Max dies). With the A20 Pro and M6 generation, Apple doubled single-die capacity to 32 cores for the first time.

Inspecting the macOS IORegistry device tree and the compiler's built-in hardware abstraction layer (HAL) parameter tables reveals that the M6 did not widen a single engine into a 32-core array. Instead, it places two identical 16-core engines side by side on the same die (`die-id = 0`): `ane@19600000` (ANE0) and `ane1@81600000` (ANE1). Each engine has its own RTKit real-time firmware processor, independent power gates, and an independent 32-step clock domain, while sharing a single DMA address translation unit (`dart-ane`) and the system's 170.5 GB/s 8-channel LPDDR5X memory subsystem. Duplicating a complete 16-core engine allows the single-engine timing closure, internal datapaths, and foundational compiler optimization passes to carry over directly from previous generations, shifting the complexity of multi-engine coordination to the compiler and kernel driver.

![M6 ANE hardware architecture](../../figs/en/light/fig4-1_hardware.png)

The diagram above illustrates the internal organization and datapaths of a single ANE engine. Inside each engine, data movement and computation revolve around two physically isolated paths:

The dark-red **weight path** is read-only: **Kernel DMA** streams model weights directly from DRAM into a **64 KiB local weight buffer** inside each of the 16 compute cores (NEs), bypassing the on-chip L2 cache and—on Core ML's default path—bypassing the 16 MiB system-level cache (SLC). Both engines share ~150 GB/s of weight read bandwidth.

The orange **activation path** is read/write: **Tile DMA** moves feature maps between DRAM and the on-chip **2 MiB L2 cache** at 35–40 GB/s per engine. Activations resident in L2 feed two distinct compute blocks: the 16-core **NE** multiply-accumulate array executes convolutions and matrix multiplications and writes results back to L2, while a separate **PE (Planar Engine)** handles element-wise arithmetic, pooling, and lookup-table activation functions. In addition, `gather` and embedding layers borrow a texture sampling unit for indexed reads.

In terms of frontend control, traditional CPUs, GPUs, and VLIW DSPs (such as Qualcomm's Hexagon) use a program counter (PC), instruction fetch, and decode hardware to execute instruction streams containing loops and conditional branches. Disassembling the `.hwx` binaries (a specialized Mach-O container) emitted by the ANE compiler reveals no machine instructions, no loops, and no data-dependent branches—the ANE is a state-driven configuration engine controlled by static **Task Descriptors (TDs)**.

![TD structure in the v24 layout](../../figs/en/light/fig5-2_td_format.png)

As shown above, the compiler translates each layer of a neural network (or a fused "convolution + bias + activation" layer) into one or more TDs. In the `v24` layout used by the M6, each TD is a packed sequence of **hardware register write packets**. It begins with a fixed 12-word (48-byte) task header recording the task ID (`tid`), total descriptor size in words (`TaskSize`), the compiler's microsecond-scale execution time estimate (`exe_cycles`), and event masks controlling firmware interrupts and trace logging at task start and completion.

Following the header are three types of register write packets, each prefixed by a 32-bit packet header: **contiguous write packets** (specifying a starting register address and word count), **16-bit masked write packets** (specifying a base register and a 16-bit bitmap selecting which subsequent registers to update, omitting unchanged configuration words), and trailing **address packets** (carrying Base Address Register `BAR` slot IDs filled in at runtime with memory offsets for weights, up to two input activations `Src1/Src2`, and one output activation `Dst`).

Sorting all registers written by a TD in address order reveals that they follow the exact order of data flow through the hardware pipeline: common tensor dimensions first, followed by Input Tile DMA, Texture/Gather unit, L2 source and ring buffer, PE, NE, and finally Output Tile DMA. In effect, Apple moved the instruction decoder out of hardware and into the offline compiler: each time the hardware task queue reads a TD, it simply distributes the register values into the configuration latches of each functional unit, launching the datapath pipeline for that layer.

---

## Compute Cores: NE MAC Array and PE Planar Engine

Once data is on chip, computation is divided between the NE MAC array and the PE Planar Engine, which differ fundamentally in both spatial parallelism and numerical precision.

### Internal Organization of the NE MAC Array

In Part 1, we measured that each NE performs 256 FP16 MACs or 512 INT8 MACs per clock cycle. Regarding how these 256 multipliers map across tensor dimensions, a common early guess was that each NE processes either "16 input channels × 16 output channels" or a fixed "16 output channels × 16 spatial pixels" per cycle.

To determine the true physical organization, we extracted per-TD cycle estimates from the compiler's internal performance model and ran hardware timing sweeps across spatial pixel count `P`, 2D tile aspect ratios, and input channel count `c` at a fixed 512 output channels. Both lines of evidence converge on a different organization: **each NE processes just 1 input channel per cycle while computing 256 (output channel × spatial pixel) combinations in parallel** (as shown on the right of Figure 4-1: one input channel's activation slice is broadcast down the columns while the corresponding weight column is broadcast across the rows; in INT8 mode, each accumulator packs 2 output channels simultaneously, doubling throughput to 512 MACs/cycle).

The split of these 256 parallel slots between output channels and spatial pixels adapts dynamically to the feature map size (such as `8 output channels × 32 pixels`, `4 × 64`, or `2 × 128`), subject to two hard spatial tiling rules:

First, **the pixel count per work unit is rounded up to a power of two with a minimum of 32 pixels**. On a 512-channel `1×P` convolution chain, sweeping `P` across 8, 16, 24, and 32 yields a flat per-layer latency of 1.00–1.14 µs; stepping `P` from 32 to 33 immediately doubles per-layer latency to 1.92 µs, where it remains flat up to 64 pixels.

Second, **spatial pixel tiles are aligned to 8 columns in horizontal width (`W`)**. For 32 total pixels, layouts of `4×8`, `2×16`, and `1×32` execute in the exact same time (1.07 µs per layer); reshaping those same 32 pixels into widths narrower than 8 columns—such as `8×4` or `16×2`—doubles and quadruples per-layer latency to 2.09 µs and 3.70 µs. Input channel count `c`, by contrast, has no power-of-two or multiple-of-16 rounding: execution time scales strictly linearly with `c`.

This hardware layout directly explains why MAC utilization varies across network geometries: any operator with fewer than 32 spatial pixels (such as `M = 1` matrix multiplications during single-token LLM decoding) or a width not divisible by 8 leaves portions of the MAC array idle. At equal FLOPs, wide-channel, compact-spatial layouts utilize the array far more effectively than narrow-channel, high-resolution layouts.

Furthermore, when each work unit contains 128 or more pixels, each NE computes at most 16 output channels per pass (Output Channel Group `OCG ≤ 16`), so the 16 NEs in a single engine cover at most **256 output channels** in a single pass. Once a layer's output channels exceed 256, the hardware must execute multiple passes and re-read the input activations from L2 on each pass:

![Call latency vs. channel count C on a 160-layer 1×1 convolution chain](../../figs/en/light/fig7-1_ocg_step.png)

As the zoomed right panel shows, across the 192–352 channel range (within a consistent host wakeup state), adding 16 channels normally adds 9–36 µs; yet stepping output channels from **256 to 272** produces a sharp **+57.0 µs** latency step, marking the exact boundary where the array spills into a second pass.

### The Q15.16 Fixed-Point Accumulator and Overflow at 32768

After mapping the MAC array's spatial geometry, we probed its numerical precision. Because FP16 convolutions take IEEE 754 half-precision floats (max normal value 65504) as inputs, weights, and outputs, it is natural to assume the MAC array uses an FP16 or FP32 floating-point accumulator internally.

When we constructed 1×1 test convolutions to control every individual product entering the accumulator, however, both the M6 and M4 exhibited distinctly non-floating-point behavior: a single product `32752 × 1` outputs `32752` normally, and `16384 + 16376` (exact sum 32760, rounding to 32768 in FP16) also outputs `32768`; yet the moment the true accumulated value reaches **32768 (2¹⁵)**—such as `32768 × 1` or `16384 + 16384`—the ANE outputs infinity (`inf`), whereas an FP16 CPU calculation outputs `32768`. Even more tellingly, this overflow is **irrecoverable**: in `16384 + 16384 - 16384 - 16384 + 1`, even though subsequent negative terms bring the net sum back down to `1`, touching 32768 on the first two terms permanently latches the output to `inf`.

At the same time, the accumulator retains far finer fractional resolution than FP16. Near `16384`, the spacing between adjacent FP16 numbers (1 ulp) is `16`, so evaluating `16384 + 2⁻¹⁶ - 16384` in FP16 on a CPU rounds to `0`; on the ANE, the exact same expression outputs **`2⁻¹⁶`** (only dropping to `0` at `2⁻¹⁸`).

![Numerical datapath of the FP16 MAC path](../../figs/en/light/fig8-1_accumulator.png)

Combining a hard magnitude ceiling strictly below 2¹⁵ (32768), a fixed fractional resolution of 2⁻¹⁶, and the TD register fields for accumulator bias shift and 5-bit output right-shift points to an unambiguous conclusion: **the ANE's FP16 MAC array does not use a floating-point accumulator at all—it uses a 32-bit signed fixed-point accumulator in Q15.16 format (1 sign bit, 15 integer bits, 16 fractional bits)**.

As illustrated in panel (a) above, when executing an FP16 convolution or matrix multiplication, the hardware first quantizes the layer bias to 2⁻¹⁶ and loads it as the initial value of the Q15.16 accumulator (which means a large negative bias can offset positive products and prevent overflow; for example, `16384 + 16384` with a bias of `-16384` outputs `16384` without overflowing). Next, each input-weight product is aligned to the 2⁻¹⁶ grid according to the sum of its two factor exponents: products whose exponent sum is at least −16 are rounded (ties away from zero) into the accumulator, whereas products with an exponent sum of −17 or less are shifted out and discarded outright even if their mantissa product is nearly 2 LSBs. Once accumulation finishes, the Q15.16 result is converted back to FP16 using round-half-away-from-zero (rather than IEEE 754 round-half-to-even). In addition, the input decoder treats FP16 values with all-one exponent bits (`NaN` and `inf`) as ordinary large numbers (`+inf` decodes to 2¹⁶, `NaN 0x7FFF` decodes to `131008`), immediately overflowing the Q15.16 accumulator to `inf`.

Compared with designs that use 37-bit integer or FP32/FP44 wide accumulators, choosing a 32-bit Q15.16 fixed-point accumulator significantly reduces silicon area and switching power per MAC unit (enabling the 0.58 pJ/MAC net energy measured in Part 1). The trade-off is that when porting FP16 or BF16 models to the ANE, developers must guard against intermediate dot-product partial sums reaching **±32768**, even when values remain well below FP16's 65504 limit.

The other two compute paths do not share this 32768 ceiling (panel b): the NE's **INT8 MAC path** uses a **32-bit signed integer accumulator** (overflowing only at 2³¹ − 1, requiring roughly 130,000 consecutive maximum `127 × 127` products) and applies dequantization scaling after accumulation, allowing valid FP16 outputs up to `64512`.

### The PE Planar Engine and 33-Point Activation Lookup Tables

When data leaves the NE array and enters the **PE (Planar Engine)** for element-wise arithmetic or activation functions, the datapath switches to standard **FP16 floating-point arithmetic**: it evaluates `65504 + 0 = 65504` without overflow and preserves subnormal numbers down to 2⁻²⁴ (sustaining ~61 G elements/s per engine on single-input chains).

For nonlinear activations and transcendental functions beyond simple ALU ops like `relu` and `abs`—including `sigmoid`, `tanh`, `gelu`, `silu`, `erf`, `sin`, `exp`, `log`, `sqrt`, `rsqrt`, and `inverse`—tracing TD register setters and inspecting the `__KERN_0` segment shows that the hardware nonlinear mode only distinguishes "none," "ReLU," and "table lookup." Every one of those functions executes through the exact same **33-point FP16 piecewise-linear interpolation lookup table (LUT)** in hardware, differing only in which 33 sample values the compiler writes into the weight segment.

![Zoomed absolute error curves for four activation functions on the ANE](../../figs/en/light/fig8-3_lut_error_zoom.png)

To extract high accuracy from just 33 FP16 points, the compiler employs three strategies depending on the function (the figure above zooms in on the measured error curves of four common activations against `float64` ground truth):

First, for bounded functions like `sigmoid` (top left), the compiler places 33 exact samples at a uniform 0.5 step across `[-8, 8]`, clamping inputs outside `±8` to 0 or 1; the error drops to near zero at every 0.5 grid line and arches between samples. Second, for symmetric or range-reducible functions, the table covers only a reduced interval: `tanh` (bottom left), `erf`, and `sin` exploit odd or periodic symmetry to store only the positive half-axis (`[0, 4]` at step 0.125 for `tanh`) or a quarter-wave; wide-range functions (`exp`, `log`, `sqrt`, `rsqrt`, `inverse`) separate the floating-point exponent to reduce the input to a single octave and tabulate only the mantissa, allowing `sqrt` and `rsqrt` to achieve maximum errors of just **1.2 ulp** and **2.1 ulp** across their entire domain without dedicated square-root hardware. Third, for higher-curvature activations like `gelu` and `silu` (right column), the 33 stored values are not exact function evaluations at the grid points (for example, `gelu(0.25)` is `0.1497` exactly, but the table stores `0.1436`), but least-squares fitted values pre-optimized to minimize average error across each segment, causing the error curve to cross zero on either side of the grid lines. (On the ANE, both the `EXACT` and `TANH`-approximation modes of `gelu` compile to the exact same 33-point table and produce bit-identical outputs.)

---

## On-Chip SRAM: 64 KiB Weight Buffers and 2 MiB L2 Cache

Feeding the NE and PE compute cores are two on-chip SRAM tiers: **each NE's 64 KiB weight buffer** and **each engine's 2 MiB L2 cache**. When a layer's weights or intermediate activations exceed these capacities, the compiler partitions work along the weight dimension and the spatial dimension, respectively.

### 64 KiB Weight Buffers and Output-Channel TD Splitting

In the `__KERN_0` segment of a compiled binary, each layer's weights are divided into 16 equal blocks (`K<sha256>_ne_0` through `ne_15`), confirming that the hardware partitions each layer across the 16 NEs by **output channels**. Each NE has a resident weight buffer ceiling of **64 KiB** (1 MiB across 16 NEs). When a layer's weights exceed 64 KiB per NE, the compiler handles it as follows:

![Splitting a layer that exceeds the weight buffer into multiple TDs](../../figs/en/light/fig5-1_weight_split.png)

On larger spatial inputs (such as 16×32 or 32×32), the compiler splits the layer along **output channels** into multiple TDs so that each TD requires at most 64 KiB of weights per NE (producing roughly `⌈weight_per_NE ÷ 64 KiB⌉` TDs per layer). For example, a 256-channel `1×9` convolution requires ~154 KiB per NE after stride-2 rewriting; the compiler splits it into three TDs of 64, 96, and 96 output channels, requiring 39, 58, and 58 KiB per NE respectively. On very small spatial inputs (such as 4×32), the compiler instead keeps all output channels in a single TD and streams the weights continuously from DRAM during execution.

### 2 MiB On-Chip L2 and Depth-First Tile Execution

Intermediate activations between layers reside in the on-chip L2 cache. By sweeping the compiler's `L2Size` option from 512 kB to 4 GB on a residual block with multiple live tensors and comparing the emitted TD sequences word by word, we found that the output matches default compilation if and only if `L2Size` is set to **2048 kB (2 MiB)** or higher; reducing `L2Size` by just 1 kB to 2047 kB forces a 0.5 MiB buffer allocated at `[1.5 MiB, 2.0 MiB)` (right up against the `0x200000` boundary) to relocate. Combined with the 17-bit L2 address field in `v24` TDs (which addresses exactly 2²¹ bytes = 2 MiB at 16-byte alignment), this confirms that **the compiler manages each ANE engine's L2 at an exact 2 MiB capacity** (4 MiB across both engines). This 2 MiB SRAM is organized into **64 banks** interleaved every 16 bytes (a 1024-byte cycle); whenever a channel plane's byte stride is an exact multiple of 1024 bytes, the compiler automatically pads the stride by 512 or 768 bytes to offset adjacent channel planes by 32 or 48 banks and prevent bank conflicts.

This capacity also explains our observation from Part 1: even though each engine's L2 holds only 2 MiB and Tile DMA bandwidth to DRAM is only 35–40 GB/s, running a deep 1×1 convolution chain with 16 MB intermediate tensors shows no latency cliff past 2 MiB. Comparing single-layer and multi-layer compiled binaries reveals the compiler's **spatial tiling and depth-first execution strategy**:

![Spatial tiling of intermediate tensors and depth-first execution order](../../figs/en/light/fig9-1_tiling.png)

When an intermediate tensor between two layers reaches or exceeds 2 MiB, the compiler slices it along the spatial dimension into `⌊tensor_size ÷ 2 MiB⌋ + 1` tiles (on longer chains where a layer's input tile and output tile must coexist in L2, the per-tile ceiling tightens to ~1 MiB, yielding `⌊size ÷ 1 MiB⌋ + 1` tiles) so that every tile fits strictly inside L2. A 16 MB intermediate tensor, for instance, is sliced into 9 tiles of ~1.78 MB each.

Crucially, the hardware does not compute all 9 tiles of layer 1, write them to DRAM, and read them back for layer 2. Instead, it executes **depth-first by tile**: tile 1 is read from DRAM into L2 once, runs continuously through layer 1, layer 2, …, up to layer `n` entirely inside L2, and writes only its final layer-`n` output back to DRAM before tile 2 begins. Regardless of how large the full feature map is, intermediate activations between fused layers never leave the ~243 GB/s on-chip L2.

---

## Dual-Engine Coordination: Partitioning, Synchronization, and Two Cost-Model Blind Spots

With the single-engine "Frontend → Compute → SRAM" pipeline clear, we can now examine the M6's central architectural addition: **how the two 16-core engines collaborate on a single neural network, and why dual-engine execution sometimes loses performance**.

Inspecting `.hwx` binaries compiled for the M6 (`h18g`) and A20 (`h19`) shows that unlike previous generations—which emit a single TD sequence—every M6 binary includes a new `__RUNTIME` operation graph segment and packs **three TD sequences** inside `__TEXT`: one **single-engine program** (`main__nonbonded`) that uses only ANE0, and two **dual-engine sequences** (`main__bonded`) assigned to ANE0 and ANE1 respectively, all sharing a single copy of the weights in `__KERN_0`. At runtime, whenever the dual-engine program contains a non-empty ANE1 sequence, Core ML launches both engines together.

![Dual-ANE partitioning modes, cross-engine synchronization, and split cost model](../../figs/en/light/fig5-3_bonded.png)

When generating a dual-engine program, the compiler chooses between two partitioning strategies for each subgraph:

The first is **(a) spatial (row or column) splitting**. Each engine processes half of the spatial rows (or half of the columns when height is 1, aligned to 128-column / 256-byte boundaries), utilizes all 16 of its NEs, and **reads a complete copy of the weights from DRAM**. On a 1×1 pointwise convolution chain, the two halves are independent and run from start to finish without communication. On operators with spatial dependencies across the split boundary—such as 3×3 convolutions (where each layer needs an overlapping halo row computed by the other engine in the previous layer), height-wise reductions (`reduce_sum`), or width-wise `softmax`—the compiler enables **(c) cross-engine synchronization**: the runtime allocates a shared scratchpad (`shared_bss`) mapped into both ANE0 and ANE1 with system-level cache (SLC) data-stream IDs (DSIDs) to exchange boundary data through the SLC, and inserts dedicated cross-engine synchronization records (`0xf0003281`, `WAIT_EXT`) at TD boundaries where one engine signals the other via hardware semaphores.

The second strategy is **(b) output-channel splitting**. If a layer in the single-engine program was already split into multiple equal output-channel passes (TDs) due to the 64 KiB per-NE weight buffer limit, the compiler simply distributes those passes evenly between ANE0 and ANE1 (for example, a 4-pass 5×5 convolution assigns 2 passes to each engine). Under output-channel splitting, **each engine reads only half of the weights**, and no cross-engine activation merge is required.

As for when the compiler decides to partition a subgraph across both engines, disassembling the spatial splitter's cost model (`LatencyInfo::ComputeSplitLatencyBonded`) reveals the decision rule shown in panel (d):

`Estimated split latency = (Σ split block compute latencies + Σ cross-engine copy & merge latency) × 0.5`

The compiler partitions a subgraph if and only if this estimated split latency is lower than the unsplit single-engine latency (where the copy-and-merge penalty is only non-negligible when each split block has 128 or fewer pixels; consequently, tiny-pixel matrix multiplications like `M = 1` LLM decoding are never split and run on a single engine, whereas convolutions with more than 128 pixels per block are almost always split).

This simple formula has **two major blind spots**, which directly explain the two dual-engine performance anomalies we observed in Part 1:

The first blind spot is that **multiplying by `0.5` assumes the two engines never contend for shared weight-read bandwidth**. As measured in Part 1, a single engine streaming weights already reaches ~150 GB/s—nearly 90% of the M6's total memory bandwidth. When the compiler chooses a spatial row split on a weight-streaming operator (such as a 16×32 `1×9` convolution), both engines read a full copy of the weights simultaneously over the shared 150 GB/s bus. While the cost model expects latency to halve, the two engines stall each other on memory reads, doubling per-layer execution time to 33.0 µs—delivering **1.0×** single-engine throughput at 100% dual-engine utilization while burning an extra ~4.6 W on the second engine.

The second blind spot is that **the formula sums the latencies of all tiles and divides by 2, rather than evaluating the critical path of the engine that receives more work**. When an intermediate tensor exceeds the 2 MiB L2 limit and is sliced into `T` spatial tiles, the dual-engine compiler does not re-tile for two engines; instead, it reuses the single-engine `T`-tile grid and assigns tile `i` as a whole unit to engine `(i ≥ ⌊T/2⌋)`:

![Tile assignment across ANE0 and ANE1 in dual-ANE programs](../../figs/en/light/fig10-2_split.png)

When the single-engine tile count `T` is even (such as width 6144 sliced into 4 tiles, or width 14336 sliced into 8 tiles), work divides evenly (`2 : 2` or `4 : 4`). Whenever `T` is **odd** (such as width 8192 sliced into 5 tiles, or width 12288 sliced into 7 tiles), whole-tile assignment cannot balance the load, and the extra tile is always assigned to **ANE1** (producing `2 : 3` or `3 : 4` splits where ANE1 carries 59.4% or 56.25% of the columns).

Because an inference call cannot complete until both engines finish, total latency is governed entirely by the slower ANE1. Firmware timestamps on a 40-layer chain at width 8192 (5 tiles) show ANE0 finishing in 913 µs and sitting idle while ANE1 works until 1341 µs—stretching execution time by 19% over an even split and reducing dual-engine throughput by **11–16%**. This even creates a counterintuitive inversion: expanding the input width by 17% from 12288 (7 tiles, `3 : 4` split) to 14336 (8 tiles, `4 : 4` even split) actually *reduces* per-layer execution time from 50.3 µs to 49.3 µs, boosting throughput by 19%.

---

Part 2 has shown how the M6 ANE pairs a compact, unchanged single-engine core—instructionless Task Descriptors, a 256-MAC/cycle Q15.16 fixed-point array, 33-point activation LUTs, 64 KiB weight buffers, and a 2 MiB depth-first tiled L2—with a compiler-driven dual-engine execution model whose static cost assumptions determine multi-engine scaling efficiency.

Hardware structure and offline compilation, however, are only half of the story. In Part 3, we examine how the host operating system schedules requests, how the kernel's CLPC controller dynamically governs ANE clock frequencies, how true hardware power decomposes once shared CPU rail interference is removed, and what software-stack pitfalls remain in the first-generation dual-engine compiler.

---

*Full technical report, experimental tools, and raw data: <https://github.com/751K/Apple-Neural-Engine-Microarchitecture-Study-M6>*
