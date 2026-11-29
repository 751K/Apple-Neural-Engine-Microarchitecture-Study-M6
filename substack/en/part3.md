# Inside the Apple M6 Neural Engine (Part 3): Host Scheduling, Dynamic Frequency Control, and Power

In Parts 1 and 2, we benchmarked the M6 Neural Engine's throughput, memory bandwidth, and application performance, and dissected its dual-engine hardware organization, instructionless Task Descriptor (TD) frontend, Q15.16 fixed-point MAC array, and 2 MiB on-chip L2 tiling strategy.

Hardware architecture and offline compilation, however, are only half of the story. At runtime, the ANE has no independent operating system, and its embedded firmware does not even choose its own clock frequency—when an inference request is dispatched, which engine it runs on, and which clock step it operates at are all governed by the host macOS kernel. In this concluding Part 3, we examine host-side runtime scheduling, the closed-loop performance controller's (CLPC) dynamic frequency governance, true component-level power after stripping out shared CPU cluster interference, and several notable software-stack defects in the first-generation dual-engine compiler, before closing with a synthesis across all three parts.

---

## Host Scheduling and Per-Call Latency Breakdown

Through static analysis of the macOS kernel cache (`kernelcache`) and the ANE's RTKit firmware image, combined with kernel `kdebug` trace events (subclass `0x06/0x1b`), we can reconstruct the complete software stack and three-tier scheduling hierarchy from a Core ML API call down to the hardware:

![From software call to hardware execution](../../figs/en/light/fig4-2_software.png)

As shown above, **model compilation/loading** and **runtime inference** travel along two separate paths.

During model loading (blue path), Core ML's underlying Espresso runtime runs its E5 segmenter across the computation graph. By fitting the segmenter's output across 482 model analysis files (`analytics.mil`), we found that beyond per-operator latency estimates, the segmenter charges a fixed **0.125 ms** launch penalty for starting an ANE subgraph, a **0.125 ms** transition penalty each time execution switches between the ANE and CPU, and an additional **0.125 ms** penalty if the final graph output lands on the ANE. Consequently, an ANE subgraph at the start or end of a model must save at least **0.25 ms** over the CPU (or **0.375 ms** if sandwiched between two CPU ops) to be offloaded; any operator involving `int32` tensors, recurrent structures such as LSTMs, or dimensions exceeding hardware limits is kept on the CPU at this stage. Curiously, Espresso's ahead-of-time driver uses the exact same per-operator latency estimate table for the M6 (`H18G`) as for the M4 (`H16G`), unaware that the M6 has two engines—making its offloading threshold overly conservative for small subgraphs on the M6. Approved ANE subgraphs are then passed to the background daemon `aned` (`ANECompilerService`), compiled into `.hwx` binaries containing TD sequences, and cached by process name.

During runtime inference (black path), requests **bypass the `aned` daemon entirely**, traveling directly from the client process through the `AppleNeuralEngine` framework into the in-kernel ANE driver (`AppleH16ANEInterface`). The kernel driver acts as the central decision maker: it maps client logical priority and QoS into the firmware's 6 priority levels, scores both engines across queued workload (`WRK`), head-of-line blocking ratio (`HOL`), power and thermal state (`CLPC`, `THROT`, `PWR`), and client preference, selects the target engine and whether to run the single-engine (`nonbonded`) or dual-engine (`bonded`) program variant, and rings the hardware mailbox doorbell to the engine's RTKit firmware processor.

The firmware processor maintains 8 general job queues across 6 priority levels (plus 1 dedicated queue for Image Signal Processor networks), supports preempting lower-priority work at TD boundaries when high-priority requests arrive, and feeds winning requests into the **hardware Task Queue (TQ)**. Each hardware TQ has **2 slots**: while one slot executes on the datapath, the second slot can be pre-loaded with the next request, enabling seamless double-buffered chaining at the hardware level.

Inside the hardware datapath, the fixed per-layer TD overhead is at most **~13 ns** (~34 clock cycles at peak frequency), and the hardware task queue itself is double-buffered; yet under single-threaded synchronous calls, every inference still incurs several hundred microseconds of extra overhead. To pinpoint where that time goes, we used `kdebug` firmware timestamps (at 24 MHz hardware timer resolution) to break down a synchronous call across every stage:

![Timeline of a single synchronous call](../../figs/en/light/fig6-1_call_timeline.png)

The timeline above compares a 16-layer shallow network and a 384-layer deep network of identical layer geometry (512 channels, 1×128, single ANE) under back-to-back synchronous calls, aligned at the moment the ANE hardware finishes the task (`t = 0`).

Before the task begins, from kernel driver submission to hardware task start, **submission-side overhead is fixed at ~30 µs** (dual-engine programs add another ~30 µs outside the task to launch and synchronize both engines). After the ANE finishes computation and raises an interrupt, however, the **completion-side overhead**—from task end until the user thread returns and submits the next call—more than doubles from **146 µs** on the 16-layer model to **319 µs** on the 384-layer model. Breaking down the sub-stages shows that firmware messaging, kernel interrupt handling, and completion marking consistently total just 35–50 µs; the increase comes almost entirely from the two sand-colored host CPU stages—**kernel driver completion handling** (rising from 21 µs to 106 µs) and **user-thread wakeup and return** (rising from 81 µs to 157 µs).

To determine whether this completion-side growth depends on the number of layers in the model or on the duration of the task, we constructed two matched convolution chain families: Group A (512 channels, 16–384 layers) and Group B (1024 channels, 4–96 layers). Because each layer in Group B performs 4× the compute of Group A, matched pairs across the two groups have the exact same total FLOPs and ANE task duration while differing by 4× in layer count:

![Post-task host overhead vs. task duration](../../figs/en/light/fig6-2_host_overhead.png)

As shown above, even though Group A (blue circles) and Group B (green squares) differ by 4× in layer count, their completion-side host overhead curves lie directly on top of each other: as long as a single ANE task runs for **~350 µs or less**, completion overhead stays low at 130–180 µs; once task duration crosses 350 µs, completion overhead climbs steeply with task duration and saturates at **~320 µs** once task duration exceeds **~660 µs**.

This growth has nothing to do with layer count—it is driven by **host CPU idle sleep depth**. When an application calls Core ML's synchronous API, the calling CPU thread blocks waiting for the ANE completion interrupt. If the ANE finishes within 350 µs, the waiting CPU core remains in a shallow idle state and wakes up immediately when the interrupt arrives. When the ANE task runs for half a millisecond or longer, macOS's CPU idle governor predicts a long wait and places the waiting CPU core into a deep power-gated sleep state, doubling the time required to wake the core, run driver completion cleanup, and reschedule the user thread.

To verify this mechanism, we ran 12 lowest-priority (`nice 20`) background spinner processes to prevent the CPU cores from entering deep sleep (red open diamonds above): completion-side overhead on the 384-layer model immediately dropped from **324 µs back down to 215 µs** (with driver completion handling falling from 106 µs to 41 µs). Furthermore, because a synchronous caller never submits the next request until the previous call returns to user space, the firmware's 2-slot hardware queue is never pre-filled during synchronous execution—leaving an inevitable **160–384 µs host idle gap** between consecutive ANE tasks. As we will see next, that idle gap directly triggers kernel frequency throttling.

---

## Clock Domains and CLPC Dynamic Frequency Control

In many accelerators (such as Intel's early NPUs or Qualcomm's Hexagon DCVS), clock frequency is managed locally by on-chip firmware. On Apple Silicon, however, the ANE firmware contains no NE frequency table and no frequency selection logic—ANE clock states are governed entirely by the host kernel's closed-loop performance controller (**CLPC**, `AppleCLPC`). To manage chip-wide power budgets centrally, the ANE kernel driver notifies CLPC of every job's submission, start, and completion, allowing CLPC's `ane_job_tracking` module to adjust clock steps dynamically.

Internally, the M6 ANE spans two independently scheduled clock domains: **each engine's dedicated NE MAC array clock domain**, and **a shared cluster (`aneshared`) clock domain housing the PE and L2**.

### The NE Clock Domain and 2.58 GHz Full-Load Frequency

In the device tree's power-management node, ANE0 (performance domain 8, `voltage-states8`) and ANE1 (performance domain 29, `voltage-states29`) each have an identical **32-step frequency table** spanning from step 1 at 804 MHz up to step 32 at **2580 MHz**. Curiously, while the ANE compiler's built-in `Soc2026BaseLine` table also has 32 entries and matches the device tree across the first 24 steps, its top 8 steps are lower, capping at **2508 MHz** (which corresponds to step 31 of the device tree table).

To determine whether the hardware actually runs at 2580 MHz or 2508 MHz under full load—given that macOS exposes no ANE frequency readout—we exploit the inverse relationship between fixed-work task duration `T` and clock frequency `f` (`T = C / f + D`). After letting the ANE sit idle for 2.5 seconds so its clock drops to the floor, we execute a weight- and activation-resident 384-layer 1×1 convolution model 800 times back-to-back and record every task's hardware duration via `kdebug`:

![Frequency ramp steps from idle under continuous calls](../../figs/en/light/fig11-1_ramp_steps.png)

As the left panel shows, per-task execution times land cleanly on discrete frequency steps. Fitting total cycle count `C` (~3.25 million cycles) using only the lowest 5 steps where both tables agree (852, 1368, 1548, 1716, and 1872 MHz) and extrapolating to full speed predicts a task duration of 1305.6 µs at the compiler's 2508 MHz versus 1269.5 µs at the device tree's 2580 MHz. Across 6 runs, the measured steady-state median task duration is **1267.5 µs**—corresponding to **2578–2584 MHz** and confirming that **the M6 NE array runs at the device tree's top 2580 MHz step under full load** (while the compiler's internal performance model underestimates peak frequency by ~3%).

The ramp trajectory also reveals several key operational time constants. First, the NE clock's active operating range spans from step 3 (**852 MHz**) to step 32 (**2580 MHz**; the lowest two entries at 804 and 828 MHz are never used). Ramping from the 852 MHz floor up past 2448 MHz takes 69–85 tasks, or **~150–190 ms** of wall-clock time. Second, running a dual-engine model continuously at full load for **5 minutes** (180,000 calls) at room temperature produces less than 0.3% latency variation across 10-second windows, with all 9 hardware and software throttle counters remaining at zero—confirming that **the M6 ANE sustains peak performance for 5 minutes without thermal throttling**. Conversely, once inference stops, the NE clock steps back down to 852 MHz within **~100 ms**; after **5.68 seconds** of inactivity, the driver's power-off timer (`HWDevicePowerOffTimerTimeOut`) powers down both ANEs simultaneously (a maintenance timer briefly wakes both engines once at 10.2 seconds to unload idle programs before powering them off again 5.7 seconds later). Once powered off, the next inference call pays a **~50 ms cold-wake penalty** (~25 ms of which is RTKit firmware boot).

### Independent Shared-Cluster (PE) Frequency Scaling and GPU Contention

Unlike the NE MAC array, the PE (Planar Engine) has no dedicated frequency table in the device tree. The compiler's performance model uses a fixed 32-entry mapping table from NE frequency to L2/PE frequency (assuming PE clock tracks 0.72–0.85× NE clock, topping out at **1.812 GHz**). When we alternate convolution models (NE) and pure element-wise models (PE) from idle, however, their speedups decouple completely: convolution task duration shrinks by 3.01× (matching `2580 ÷ 852 = 3.03×`), whereas PE task duration shrinks by only **2.63×**, and we frequently observe moments where convolutions have already reached peak speed while PE tasks remain stuck at their lowest clock step.

Inspecting `AppleCLPC` kernel symbols confirms that alongside the two NE performance domains, CLPC independently manages an **`ANE Shared Cluster` (`aneshared`)** domain—housing the PE and on-chip L2:

![Frequency scaling behavior of the ANE shared cluster (PE)](../../figs/en/light/fig11-2_pe_ramp.png)

Aligning PE task durations with IOReport SoC voltage-domain residency reveals two behaviors with direct practical consequences:

First, **the shared cluster ramps up much more slowly than the NE array** (panel a). After a cold start, NE workloads (blue) exceed 2× their floor speed within 150 ms; pure PE workloads (green) linger at their lowest clock step (~1193 µs) for **0.4–0.5 seconds** before beginning to accelerate, oscillating for several hundred milliseconds and taking **~0.8 seconds** to stabilize at full speed (466 µs). Any inference workload lasting less than half a second therefore executes its element-wise, LayerNorm, and LUT activation layers entirely at low clock speed.

Second, **when the GPU streams from memory concurrently, the shared cluster is repeatedly forced back down to its slowest clock step** (panels b and c). When we start a read-only Metal memory kernel on the GPU 1.5 seconds before launching the PE workload, the PE's attempts to ramp up are repeatedly pushed back to the floor, slowing element-wise execution by up to **2.6×**. Panel (c) rules out voltage starvation: while the GPU is active, the SoC voltage domain is pinned at its highest level (`VOVD2`) from start to finish. Combined with the presence of a fabric power limiter (`fabric_power_limiter`) inside CLPC, this indicates that when the GPU saturates the SoC interconnect power budget, CLPC throttles the ANE shared cluster while leaving NE convolution clocks untouched.

### CLPC's 77% Utilization Target and the Host-Overhead Downclocking Loop

Having established the operating ranges of both clock domains, we next examine the control rule CLPC uses to step the NE clock up or down.

Because CLPC primarily receives job start and completion timestamps from the driver, its key feedback signal is **ANE time utilization (busy duty cycle)**. To probe CLPC's control law as a black box, we inserted a controlled thread sleep `G` (swept from 0 to 3000 µs) before each synchronous call to widen the inter-task idle gap, recording steady-state task duration, clock step, and busy ratio via `kdebug`:

![ANE clock step and busy ratio across pre-call sleep intervals](../../figs/en/light/fig12-1_utilization_target.png)

The measurements above uncover a striking closed-loop behavior:

When the added sleep `G` is 100 µs or less, total inter-task idle time (including the host's own ~384 µs completion/submission gap) is 384–433 µs; even with the NE running at its **2580 MHz** ceiling (task duration 1267.5 µs), the ANE's busy ratio is `1268 ÷ (1268 + 384) ≈ 77%`. The moment `G` increases from **150 µs to 400 µs** (stretching total inter-task idle time from 517 µs to 1132 µs), the median NE clock step in panel (a) steps down progressively from **1788 MHz all the way to the 852 MHz floor**, stretching per-task execution time from 1789 µs out to 3807 µs. As a result, in panel (b), **the ANE's busy ratio stays completely flat at 76–77% across the entire `G = 0` to `400 µs` range**—only dropping to 62% at `G = 1000 µs` once the clock hits the 852 MHz floor and cannot step down any further.

Across broader sweeps (spanning single and dual engines, varying task durations, and idle gaps up to 14 ms), this ~77% constant busy ratio holds whenever the per-call idle gap is within ~1 ms; at multi-millisecond idle gaps, CLPC's behavior closely matches **an exponential moving average of utilization sampled at job completion, with time constant `τ ≈ 6.5 ms` and a target around `80%`** (similar to the Linux kernel's `schedutil` governor, which targets 80% utilization). The figure below shows CLPC's dynamic step response when toggling `G` periodically between `1000 µs ↔ 0` and `200 µs ↔ 0`:

![Step response of the CLPC frequency controller](../../figs/en/light/fig12-2_step_response.png)

Under synchronous calls, ramp-up (~143 ms median to pass 2448 MHz) and ramp-down (~138–167 ms to reach 852 MHz) proceed at comparable speeds, with step sizes tapering as utilization approaches the target.

This "hold 77% busy ratio" control law produces a **counterintuitive feedback loop** in edge deployments: **the larger the host dispatch overhead relative to task duration, the lower the clock frequency CLPC assigns to the ANE**.

Specifically, synchronous calls incur a fixed 160–384 µs host idle gap between tasks. On a large task lasting 1.3 ms or longer, the 384 µs gap represents ~23% of the cycle, allowing busy utilization to reach 77% and keep the ANE near 2580 MHz (though host jitter still causes ~10% of tasks to dip to lower steps, which is why switching to back-to-back asynchronous calls in Part 1 shortened mean task duration by 9%). On smaller models—or models sliced into many short subgraphs—where each task lasts only a few hundred microseconds, fixed host overhead consumes 30–50%+ of the cycle, pushing true ANE utilization below 77%. Seeing low utilization, CLPC actively steps the ANE clock *down* toward 1 GHz or 852 MHz to stretch each task until the busy ratio climbs back to 77%. That is why merging model chunks and keeping multiple asynchronous requests in flight yield speedups far beyond what raw arithmetic utilization alone would predict.

---

## Power Decomposition and Energy Efficiency Curves

To measure true ANE power and energy efficiency on the M6 (and M4), we first have to navigate around a hardware telemetry pitfall in the power rails.

### The Shared Power-Rail Pitfall and CPU Cluster Subtraction

On the M6 running macOS 27, the built-in `powermetrics` utility does not report ANE power. Reading AppleSMC's 59 hardware power keys directly reveals a rail named **`PP0b`** that tracks ANE activity closely: it reads `0.00 W` at system idle and rises to `11.3 W` under dual-engine FP16 convolution load.

At first glance, `PP0b` looks like a dedicated ANE power rail. Yet when we leave the ANE completely powered off and spin up dummy threads on the CPU, a single thread spinning on a Super core (S-core) drives `PP0b` to **7.5 W**; spinning on 2 S-cores and 4 Performance cores (P-cores) drives `PP0b` to **14.4 W**; whereas pinning 6 spinning threads to the 6 Efficiency cores (E-cores) leaves `PP0b` at **`0.0 W`**.

Cross-checking `PP0b` against IOReport's per-cluster CPU energy histograms confirms that **`PP0b` is not exclusive to the ANE—it simultaneously powers the ANE and the CPU's `PACC0` high-performance cluster (the 2 S-cores and 4 P-cores)** (repeating the test on the M4 confirms the exact same shared rail). Treating `PP0b` directly as ANE power without subtracting `PACC0` severely inflates power readings whenever the host calling thread is active on a big core. For instance, when calling a small 16-layer model synchronously at ~3700 calls/s (268 µs/call), net ANE power is only **2.08 W** (at most **0.13 mJ** of fixed ANE energy per call), whereas the host CPU thread submitting requests and waking from interrupts drives `PACC0` to **7.29 W** (~6 W above idle, or **1.6 mJ per call**)—meaning **under high-frequency small calls, the host CPU burns at least 4× more dispatch energy than the ANE's own fixed overhead**.

All ANE power figures in our study therefore sample SMC's `PP0b` (alongside the memory controller/DRAM rails `PP2b + PP4b` and total system power `PSTR`) synchronously with IOReport's `PACC0` cluster power histogram, computing `Net ANE Power = (PP0b − PACC0) − power-off baseline difference`.

### Component-Level Power Breakdown and Zero-Activation Savings

By running workloads that selectively saturate the MAC array, weight streaming, and the PE Planar Engine—and by sweeping zero-activation ratios—we can decompose net ANE power across functional subsystems and individual operations:

![Decomposition of ANE power and per-operation energy](../../figs/en/light/fig13-1_power_breakdown.png)

Panel (a) and panel (b) above highlight four key findings:

First, **single- vs. dual-engine full-load power and shared overhead**. On a weight-resident 384-layer FP16 convolution chain, a single engine draws **6.2 W** net power (**2.5 TFLOPS/W**, total wall power 9.9 W), while dual engines running together draw **10.8 W** (**2.8 TFLOPS/W**, wall power 16.8 W). Because dual-engine power is **~1.6 W** less than twice single-engine power (`12.4 W`), roughly 1.6 W is shared uncore/interconnect overhead paid as soon as one engine is active, while each active engine's compute array adds **~4.6 W**.

Second, **per-MAC energy**. Subtracting the 1.6 W shared overhead, each FP16 MAC (2 FLOPs) consumes just **0.58 pJ** (or 0.79 pJ/MAC on a single engine and 0.72 pJ/MAC on dual engines without subtracting shared overhead). Under W8A8 integer convolution, subtracting weight-read power yields a net INT8 MAC energy of **0.42 pJ** (0.45 pJ after crediting back baseline compute, or 0.59 pJ unsubtracted)—roughly **70–80%** of an FP16 MAC.

Third, **data movement costs orders of magnitude more energy than arithmetic**. On a workload streaming 100 MB of weights per call from DRAM at 96.6 GB/s, net ANE power (2.19 W) plus memory-rail delta (1.83 W) totals ~4.0 W, translating to **~42 pJ per byte read from DRAM** (~19 pJ/B on the memory rail and ~23 pJ/B in ANE DMA). Streaming a single 2-byte FP16 weight (~84 pJ) from DRAM therefore costs as much energy as executing **~145 FP16 MACs**. Even inside the on-chip 2 MiB L2, a PE element-wise addition or multiplication (reading two operands from L2 and writing one result back) consumes **53 pJ** or **61 pJ per element**—equivalent to 90–105 FP16 MACs.

Fourth, **all-zero activations cut dynamic power by 58% without changing execution time**. While the ANE does not skip cycles on zero activations, switching input activations from random values (or non-zero constants) to all zeros (or all `−0`) on a zero-bias 128-layer convolution chain leaves execution time identical (690 µs) while dropping net ANE power from **5.11 W to 2.16 W**—a **58% reduction** (cutting per-MAC energy from 0.82 pJ to 0.35 pJ; the M4 shows the exact same 58% drop). Testing 50%, 75%, and 90% activation sparsity with aligned-pair versus staggered and random zero patterns confirms that this power reduction operates **element by element** (aligned pairs differ from random zeros by only 1–4%), driven by multiplier operand gating or reduced switching, with an extra ~0.9 W saved when half of the channels are zeroed out as a contiguous block.

### Frequency Steps vs. Per-Inference Energy

Because CLPC steps the ANE clock down when inter-call idle gaps widen, we can compare per-inference energy across clock steps on the same single-engine FP16 convolution model (12.9 billion MACs per inference) by sweeping pre-call sleep `G` from 0 to 6400 µs:

![Per-inference ANE energy and latency across pre-call sleep intervals](../../figs/en/light/fig13-2_energy_vs_level.png)

When called back-to-back (`G = 0–100 µs`), the ANE runs at its **2580 MHz** peak, completing each inference in **1.54–1.65 ms** at **~6.2 W** and consuming **10.1–10.4 mJ** per inference.

As soon as the inter-call pause reaches **300 µs or more**, CLPC drops the NE clock to **1032 MHz** and down to the **852 MHz** floor (`G ≥ 800 µs`). Although per-inference latency stretches by ~2.8× to **4.56–4.79 ms**, average ANE power plummets to **0.31–0.71 W**—cutting **per-inference energy to just 3.4–4.0 mJ, roughly one-third (1/2.6 to 1/3.1) of peak-clock energy**, and tripling energy efficiency from 2.5 TFLOPS/W to **7.2 TFLOPS/W** (**0.28 pJ** per FP16 MAC).

This curve demonstrates two hardware properties: first, during brief idle intervals while the ANE remains powered on, clock gating reduces static leakage to near zero (measured below 0.05 W), so running longer at a lower clock does not accumulate significant leakage energy; second, the lower core supply voltage at 852–1032 MHz delivers a nearly 3× dynamic energy reduction. For delay-tolerant background inference, operating the ANE at its lower clock steps is far more energy-efficient than racing to peak clock.

---

## Notable Software-Stack Defects in the Dual-Engine Compiler

Across our experiments, we saw that while duplicating the 16-core engine on the M6 and A20 Pro cleanly doubled hardware peak throughput, the new dual-engine compilation passes layered onto the single-engine compiler still exhibit several rough edges. Beyond the two cost-model blind spots analyzed in Part 2 (ignoring shared weight-read bandwidth on row splits, and assigning the extra tile of an odd-numbered L2 tile grid to ANE1), four software-stack defects stand out:

![Compilation time vs. layer count on single-engine and dual-engine targets](../../figs/en/light/fig5-4_compile_time.png)

First, **dual-engine compilation time scales super-linearly on element-wise chains, and Core ML first-load compilation is pinned to the E-cores**. As the log-log plot above shows, compiling an element-wise chain (`y ← y·u + u`) for a single-engine target (`h18` or the M4's `h16g`) scales linearly with depth at ~1.5 ms per step, finishing 512 layers in **0.39 seconds**. On the M6's dual-engine target (`h18g`), a super-linear search in the dual-engine pass causes compile time to scale with the **3.5–3.8th power** of layer count, taking **178.6 seconds** at 512 layers (**458× slower**). Compounding this, when an app loads a model for the first time via Core ML, `ANECompilerService` inherits the background adaptive scheduling role (`ProcessType = Adaptive`) of its parent daemon `aned`: regardless of how high the client sets thread QoS, macOS schedules all compilation threads exclusively onto the **6 Efficiency (E) cores**, making Core ML first-load compilation another **2.7× slower** than running the compiler in-process on an S-core.

Second, **compiling the Whisper audio encoder for dual engines writes up to 78 GB of hidden swap files—and continues filling the system disk even after the client app is killed**. When loading WhisperKit's `Whisper large-v3-turbo` audio encoder (1.2 GB weights, unrolled into 15,849 ops including 5,120 `einsum` ops), the M4 compiles the model in 80 seconds using 1.3 GB of peak disk space. On the M6 (`h18g`), compilation runs for over 20 minutes while devouring tens of gigabytes of disk space. Tracing file and `mmap` syscalls inside the compiler reveals that the dual-engine spatial splitter's global refinement pass (`TileWithGlobalRefinement → MergeConvolutions`) repeatedly creates merged `float32` weight copies inside an unlinked, append-only file-backed allocator (`anecompiler.swap.*` managed by `ZinIrFileBacking`) that never frees intermediate allocations until compilation exits. Truncation tests show disk usage grows linearly at **~2.4 GB per encoder layer** (~60× the layer's raw weights), projecting to **~78 GB for all 32 layers**. Worse still, `ANECompilerService` runs as `root` with no disk quota, no timeout, and no cancellation hook when the client disconnects: killing the hung app leaves `ANECompilerService` writing swap files in `/Library/Caches/com.apple.aned/` until free system disk space drops to 121 MB and macOS purges the entire system-wide ANE compilation cache.

Third, **deep 1×1 convolution chains crash the dual-engine compiler with a stack overflow at 387 layers, causing Core ML loads to hang indefinitely or silently fall back to the CPU**. On a 64-channel, width-1024 1×1 convolution chain, the M4 compiles 448+ layers without issue; on the M6 (`h18g`), the dual-engine parallel attention-branch search (`FindIntraANEParallelism`) recurses once per layer and overflows the thread guard page (`SIGBUS`) at **layer 387**. When `ANECompilerService` crashes during a Core ML load, 387- and 392-layer loads hang indefinitely (blocking all other processes on the machine from loading ANE models until `aned` is killed), while 388+ layer models silently fall back to the CPU without warning and run more than 100× slower.

Fourth, **multithreaded synchronous calls to the same model within a single process are serialized**. Calling `predictionFromFeatures:` synchronously from multiple threads in one process—even across separate `MLModel` instances—serializes all requests onto ANE0 at 1.0× throughput; driving both engines from a single process requires using the asynchronous completion-handler API with 2 or more requests in flight. (In addition, single-image batch-1 ResNet-50 on the M6 exhibits a 5.9% top-1 classification discrepancy against the GPU when partitioned across both engines, whereas batch-16 on the M6 and all batch sizes on the M4 match the GPU.)

---

## Summary

Looking back across all three parts of this study, we can synthesize a complete picture of the Apple M6 Neural Engine along two dimensions: generational hardware evolution and hardware-software division of labor.

From the M1 to the M6, Apple has followed a clear **"stable core, expanding periphery"** roadmap. Since the M1, the internal microarchitecture of a single 16-core engine has remained remarkably constant: an instructionless Task Descriptor (TD) pipeline, 256 FP16 / 512 INT8 MACs per core per cycle, a 32-bit Q15.16 fixed-point accumulator, a 33-point piecewise-linear activation lookup table, 64 KiB of weight buffer per core, and a 2 MiB (64-bank) on-chip L2 cache. Every generational performance leap has come from outside that core: raising full-load clock frequency from ~1.14 GHz on the M1 to 2.58 GHz on the M6, expanding Kernel DMA weight read bandwidth from 51 GB/s to ~150 GB/s, broadening native compressed and sparse weight formats from 7 to 21, and—on the A20 Pro and M6—duplicating the entire 16-core engine on a single die to reach direct-convolution theoretical peaks of 42.3 TFLOPS (FP16) and 84.5 TOPS (INT8), boosted further to 31.0 TFLOPS / 62.1 TOPS per engine on 3×3 convolutions via hardware Winograd.

Architecturally, the ANE embodies a radical **separation of hardware and software responsibilities**. The silicon itself is stripped down to a pure dataflow state machine—with no instruction decoder, no branch predictor, and no local frequency governor—pushing net energy per FP16 MAC down to 0.58 pJ at peak clock (and 0.28 pJ, or 7.2 TFLOPS/W, at its 852 MHz low-power step) and beating the on-die GPU in system energy efficiency across every tested workload. In exchange, control complexity is split in two: the first half is pushed into the **offline compiler** (operator segmentation, depth-first L2 tiling, register packet packing, and dual-engine spatial/channel partitioning), while the second half is pushed into the **host macOS kernel** (request arbitration across engines and CLPC's 77%-utilization closed-loop frequency control).

That division of labor is why the ANE's real-world performance cannot be reduced to a single peak TOPS number. When compute is dense, intermediate activations stay inside the ~243 GB/s 2 MiB on-chip L2, and requests stay continuously in flight, the dual engines deliver 96% scaling efficiency and run 4-bit 4B local LLMs at 45–60 tokens/s while drawing roughly 2 W on the accelerator itself. Conversely, whenever a workload spills activations across the 35–40 GB/s Tile DMA path, contends for the shared 150 GB/s weight bus under a naive row split, lands on an odd L2 tile count that skews work onto ANE1, or suffers large synchronous host dispatch gaps that cause CLPC to downclock the array, the hardware's doubled compute capacity is rapidly diluted. As Apple Silicon enters the dual-engine ANE era, the hardware foundation is remarkably solid; refining the dual-engine compiler's cost model and compilation scalability will be the key to unlocking the full potential of this 32-core accelerator.

---

*Full technical report, experimental tools, and raw data: <https://github.com/751K/Apple-Neural-Engine-Microarchitecture-Study-M6>*
