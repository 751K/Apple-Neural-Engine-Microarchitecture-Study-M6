# Inside the Apple M6 Neural Engine (Part 1): Compute, Bandwidth, and Real-World Workloads

Every year when Apple updates its A-series and M-series chips, a wave of reviews and deep dives examines the CPU and GPU improvements. The Neural Engine (ANE), by contrast, is usually glossed over with a single convolution throughput figure. Yet on the latest A20 Pro and M6 generation, the ANE is the most aggressively expanded block on the die: on the A20 Pro, CPU and GPU die areas actually shrank slightly compared to the previous generation, whereas the ANE area grew by roughly 60%, doubling from the long-standing 16-core design to 32 cores. The M6 inherits this exact 32-core architecture and clocks it even higher. Using the M6 as our primary testbed—paired with head-to-head control measurements on an M4—this three-part series systematically examines the ANE's performance, internal microarchitecture, scheduling, frequency control, and power efficiency.

Part 1 examines the ANE's convolution throughput, special hardware acceleration paths such as Winograd and weight sparsity, weight and activation memory bandwidth, and end-to-end performance across real-world workloads.

---

## Convolution Performance

In earlier chip reviews, Geekerwan measured peak ANE throughput using a custom convolution benchmark, reporting 44 TOPS (FP16) and 73 TOPS (INT8) on the A20 Pro, and **53.8 TOPS (FP16)** and **81.7 TOPS (INT8)** on the higher-clocked M6. To understand what hardware states these numbers correspond to, we first need to examine how ANE convolution throughput is measured and how it behaves across different execution regimes.

Directly benchmarking the ANE is easily skewed by two factors. First, every Core ML dispatch travels through the system daemon and kernel driver, adding several hundred microseconds of fixed host overhead for submission and completion notification. On a shallow network, most of the wall-clock time is spent on this host round-trip rather than on the compute array. Second, once a model's weights exceed on-chip buffer capacity, execution becomes bottlenecked by streaming weights from DRAM rather than compute.

To isolate the speed of the MAC array itself, we construct a deep chain of 512-channel 1×1 convolutions in which all layers share a single set of weights—keeping the weights resident on chip—and scale the depth up to 384 layers. Taking the elapsed-time slope between 256 and 384 layers (where linearity is cleanest) strips out the fixed per-call dispatch overhead and yields the pure marginal execution time per layer.

By varying the spatial width of the input tensor, this benchmark also cleanly separates single-engine and dual-engine execution. Rather than widening a single engine from 16 cores to 32 cores, the M6 integrates two identical 16-core engines (`ane0` and `ane1`) on the same die. At an input spatial size of 1×128, the compiler emits a program that runs on a single engine; when the input is widened to 1×256, the compiler automatically partitions the workload across both engines in parallel:

![Call latency and marginal throughput on single vs. dual ANE](../../figs/en/light/fig10-1_bonded_scaling.png)

Measured by the slope method, a single engine executes each layer in 3.26 µs, corresponding to **20.6 TFLOPS** in FP16. With both engines running on double the spatial width, compute work per layer doubles while per-layer latency rises by just 0.14 µs (to 3.40 µs), reaching **39.5 TFLOPS**—a **1.92×** speedup (96% scaling efficiency). On a 1×1 convolution chain with independent per-layer weights and a 32×32 spatial size, marginal throughput beyond 36 layers reaches up to **40.9 TFLOPS**.

These measurements match the hardware's theoretical peak closely. Each compute core (NE) executes 256 FP16 multiply-accumulates per cycle (counted as 512 FLOPs by standard convention), and our full-load clock measurements put the M6 NE array at **2.58 GHz**. A single 16-core engine therefore has a direct-convolution theoretical peak of **21.1 TFLOPS** in FP16, and the two engines combined reach **42.3 TFLOPS**. Our measured 20.6 and 39.5 TFLOPS achieve 97.5% and 93% of theoretical peak, respectively.

If we instead include the fixed per-call dispatch overhead in the total elapsed time—as standard end-to-end benchmarks do—effective throughput varies dramatically with network depth. The figure below compares end-to-end throughput on the M6 and M4 across a 512-channel, 32×32 1×1 convolution chain as depth increases:

![End-to-end throughput vs. chain depth on M6 and M4](../../figs/en/light/fig7-4_depth_throughput.png)

On shallow networks of 8 layers or fewer, the several-hundred-microsecond host dispatch overhead dominates total runtime, leaving the M6 with almost no visible advantage over the M4. Only beyond 16 layers—where compute time significantly exceeds fixed dispatch overhead—does the M6's dual-engine throughput pull ahead. Notice the sharp dip in the M6 FP16 curve around 32 layers (both 32 and 34 layers run roughly 100 µs slower than the fitted trend). Inspecting Core ML's execution plan (`MLComputePlan`) reveals that out of all 28 tested depths, only those two FP16 models contain a CPU segment: Core ML unexpectedly places the final layer's `relu` on the CPU, introducing an extra cross-device data conversion and synchronization round-trip.

Beyond network depth, the host submission mode also determines whether both engines can be kept busy. For models with smaller input dimensions where the compiler only emits a single-engine program, calling Core ML's synchronous interface from a single process serializes requests even across multiple CPU threads—leaving the second engine completely idle and introducing a ~23% host idle gap between consecutive tasks.

![Relative throughput across submission modes within a single process](../../figs/en/light/fig10-3_submit_modes.png)

Taking single-threaded synchronous calls as the 1.00× baseline, switching to Core ML's asynchronous completion-handler API (`predictionFromFeatures:completionHandler:`) with 4 requests in flight allows the kernel driver to dispatch requests across both engines concurrently. Both engines reach 100% utilization, and total throughput climbs to **2.83×** the synchronous baseline—matching the 2.82× achieved by running two separate processes. Notably, 2.83× exceeds the 2.60× (`2 ÷ 0.77`) that would result solely from engaging two engines and eliminating the 23% host idle gap. The extra ~9% gain comes from shorter per-task execution times: under synchronous calls, the idle gaps between tasks cause the host power controller to step down the ANE clock on roughly 10% of tasks (mean task duration 1472 µs vs. median 1326 µs), whereas back-to-back asynchronous requests keep the hardware pinned at peak clock (mean 1353 µs). Batch submission (`predictionsFromBatch:` with batch size 8) reaches 2.46×, leaving ~20% idle time on both engines. On weight-streaming-bound models, where a single engine already saturates the memory bus, both asynchronous calls and dual processes top out at **1.42×**, with virtually all of the gain coming from eliminating host idle gaps.

### FP16 vs. INT8

In integer precision, each NE executes 512 INT8 MACs per cycle—twice its FP16 rate. At 2.58 GHz, the theoretical INT8 direct-convolution peak is **42.3 TOPS** for a single engine and **84.5 TOPS** across both engines. Geekerwan's measured 81.7 TOPS on the M6 represents 96.7% of this dual-engine INT8 direct-convolution ceiling.

In practice, however, whether quantizing an operator to INT8 doubles throughput over FP16 depends on the kernel shape and whether activations are quantized alongside weights. On a compute-dense 512-channel, 16×16 3×3 convolution chain, quantizing both weights and activations to INT8 (W8A8) yields a single-engine marginal throughput of **62.1 TOPS**—an exact **2.0×** speedup over FP16 on the same shape (31.0 TFLOPS), fully realizing the doubled integer MAC rate.

On a 1×1 convolution chain, by contrast, W8A8 falls far short of 2×: on a single engine, W8A8 (27.5 TOPS) is only 1.3–1.5× faster than FP16, and on dual engines W8A8 (38.6 TOPS) merely ties FP16 (39.5 TFLOPS). Hardware performance counters reveal why: when executing the FP16 1×1 chain, intermediate activations remain entirely inside on-chip L2 cache with near-zero DRAM traffic; when switched to W8A8, the compiler splits each layer into three separate tasks (input quantization, integer convolution, and output dequantization), breaking on-chip residency and generating 22–28 GB/s of continuous DRAM read/write traffic per engine. A workload that was purely compute-bound in FP16 becomes bottlenecked by activation data movement in W8A8.

What if we quantize only the weights to INT8 (W8) while keeping activations in FP16? On compute-bound layers where weights already reside on chip, W8 and FP16 run at the exact same speed (both take 1011–1012 µs for 48 layers). Weight-only quantization decompressed into the FP16 datapath does not unlock the INT8 MAC array; its benefit lies entirely in cutting weight byte volume in half on memory-bound layers that must stream weights from DRAM.

### Generational Performance and Energy Comparison

Comparing the M1, M4, and M6 illustrates Apple's scaling trajectory for the ANE. From M1 to M4, Apple kept the single-engine 16-core design and scaled performance primarily through clock frequency: the M1 ran at ~1.14 GHz (~12 TFLOPS FP16 slope throughput), while the M4 raised its top compiler frequency entry to 2.364 GHz (~19 TFLOPS FP16 slope; 18.5 TFLOPS FP16 and 36.0 TOPS W8A8 measured end-to-end at 48 layers). On the M6, single-engine clock rises by another ~10% to 2.58 GHz (20.6 TFLOPS single-engine direct convolution), and duplicating the engine doubles total direct-convolution throughput to 39.5 TFLOPS. The A20 Pro shares this exact dual-engine architecture at a slightly more conservative mobile clock target.

On the power side, because M6 telemetry combines the ANE and the CPU performance cluster on a shared power rail (`PP0b`), we isolate net ANE power by holding CPU state constant and subtracting the baseline difference. Under sustained FP16 full load, a single M6 engine draws **6.2 W** net power, while running both engines draws **10.8 W**—indicating that roughly 1.6 W is shared uncore and fabric overhead, while each active engine adds ~4.6 W of dynamic power. Subtracting the shared overhead, the M6 consumes **0.58 pJ** per FP16 MAC (0.72–0.79 pJ unsubtracted) and **0.42 pJ** per INT8 MAC (0.59 pJ unsubtracted). Furthermore, when inference requests arrive with short pauses between calls so that the power manager keeps the ANE at its lowest clock step, per-inference energy drops to roughly one-third of peak-clock energy (1/2.6 to 1/3.1), at the cost of ~2.8× longer latency.

In head-to-head system energy efficiency (total wall power minus idle power) across two identically configured 16 GB Mac minis (M6 vs. M4), the M6 improves LLM decoding efficiency from 1.91 to **2.55 tokens/J** (and from 4.55 to **5.32 tokens/J** on an M6-tailored configuration) and text detection from 3.06 to **3.32 images/J**, while outperforming the on-die GPU by 1.09× to 4.3× in energy efficiency across every tested workload.

---

## Winograd Acceleration, Sparsity, and Wide Kernels

We established earlier that the M6's dual-engine FP16 direct-convolution theoretical ceiling is 42.3 TFLOPS. Why, then, did Geekerwan's custom convolution benchmark report **53.8 TOPS** in FP16 on the M6, and why did our own single-engine 3×3 convolution benchmark above reach 31.0 TFLOPS—well past the 21.1 TFLOPS single-engine ceiling? The answer is that under specific operator and weight conditions, the ANE hardware engages arithmetic-reducing acceleration paths; conversely, certain kernel geometries trigger slow fallback paths or drop back to the CPU altogether.

### Hardware Winograd Acceleration

In convolutional networks, the 3×3 convolution is the most common spatial feature extractor. Computing a 2×2 output tile via standard direct convolution requires 9 multiplications per output pixel, or `4 × 9 = 36` multiplications across the 4 pixels.

The **Winograd minimal filtering algorithm** (commonly `F(2×2, 3×3)` for 3×3 kernels) reduces this multiplication count through a linear transformation. Using small fixed constant matrices, it transforms a 4×4 input tile and the 3×3 weight kernel into the Winograd domain, where the 2D sliding-window convolution reduces to a 4×4 element-wise matrix multiplication requiring just `4 × 4 = 16` multiplications, before applying an inverse transform back to the 2×2 spatial output. At the cost of extra additions and subtractions, multiplication count drops to `16 / 36 = 1/2.25` of direct convolution (a 2.25× theoretical reduction) while producing the exact same mathematical result.

The M6 ANE hardwires these Winograd transform matrices into its datapath. Inspecting compiled binaries shows that the weight segment of a 512-channel 3×3 convolution still occupies exactly `512 × 512 × 9 × 2` bytes—meaning the compiler does not pre-expand weights offline into 4×4 tiles; instead, the transformation happens on the fly in hardware. Because external benchmark tools still compute effective FLOPs using the standard direct-convolution formula (9 MACs per output pixel), engaging hardware Winograd pushes apparent throughput well past the direct-convolution physical ceiling.

On a 512-channel, 16×16 3×3 convolution chain, a **single M6 engine** achieves an effective FP16 marginal throughput of **31.0 TFLOPS**—1.47× its direct-convolution peak (realizing ~65% of the theoretical 2.25× reduction)—and **62.1 TOPS** in W8A8. 1D `1×3` convolutions enjoy a corresponding 1D Winograd acceleration. However, the hardware trigger rules are strict: only standard dense 3×3, grouped 3×3, and 1×3 convolutions activate Winograd. Depthwise 3×3 convolutions, 5×5 convolutions, stride-2 downsampling convolutions, and dilated convolutions all fall back to direct convolution (for example, adding dilation = 2 to the same 512-channel, 16×16 3×3 chain drops single-engine throughput from 31.0 down to 14.6 TFLOPS). Even standard 3×3 convolutions do not enable Winograd at smaller tensor dimensions such as 256 channels at 8×16.

### Weight Sparsity and Zero-Skipping

A second path that pushes effective throughput past the dense ceiling is **weight pruning (sparsity)**. When a model is exported with Core ML's pruning metadata, the ANE MAC array skips zero weights during execution. On a weight-resident single-engine 1×1 convolution chain, setting weight sparsity to 50%, 75%, and 90% reduces per-layer execution time to 0.66×, 0.42×, and 0.36× of the dense baseline—corresponding to effective single-engine FP16 throughputs of **29.5 TFLOPS**, **46.8 TFLOPS**, and **53.6 TFLOPS** when counted by dense MACs:

![Relative per-layer execution time vs. weight pruning ratio](../../figs/en/light/fig7-3_pruning.png)

Comparing the M6 and M4 pruning curves above highlights three hardware characteristics. First, **the ANE's zero-skipping hardware does not require structured sparsity**. In the left panel (1×1 convolution), random unstructured pruning (circles) and 2:4 / 1:4 structured pruning (squares) lie on top of each other. Whereas many edge NPUs (such as the Arm Ethos-U85) only accelerate 2:4 structured sparsity and early academic designs (such as Eyeriss v1) only gated clocks to save power without speeding up execution, the ANE decodes and skips compressed unstructured weight streams directly in hardware, without requiring models to be retrained under a 2:4 constraint.

Second, **pruning a 3×3 convolution disables hardware Winograd**. In the right panel, pruning 50% of the weights on an M6 3×3 convolution actually makes the layer 5–15% *slower* than the dense unpruned layer. Enabling sparse weight encoding forces the compiler to turn off Winograd and revert to direct convolution with zero-skipping; at 50% sparsity, the time saved by skipping zeros does not make up for losing the 1.47× Winograd boost, and pruning only yields a net speedup above 75% sparsity (reaching 0.32–0.34× latency, or ~87 TFLOPS effective, at 90% sparsity).

Third, **the hardware only skips zero weights, not zero activations**. Holding weights dense while masking 0% to 90% of input activations to zero produces no change in execution time (though all-zero activations cut dynamic power by ~58%, as we will examine in Part 3).

Together, hardware Winograd and weight zero-skipping cleanly explain the 53.8 TOPS FP16 figure reported in third-party testing: across two engines, any convolution benchmark that either uses a Winograd-eligible 3×3 kernel or initializes weights with zeros that trigger zero-skipping will naturally report an effective FP16 throughput above 50 TFLOPS.

### Elongated Convolution Kernels

In contrast to these acceleration paths, wide horizontal convolution kernels hit a sharp performance cliff. The ANE's native stride-1 convolution datapath supports kernel widths up to 8 columns. When a kernel's width falls between 9 and 15 (such as the `1×9` convolutions common in speech and sequence models), the compiler rewrites the layer into a stride-2 zero-padded sparse representation. At that point, performance is bottlenecked neither by the MAC array nor by DRAM byte bandwidth, but by a shared internal element decoder capped at roughly 75 billion weight elements per second—quantizing the weights to INT8 to halve their byte size does not reduce execution time at all. Once kernel width reaches 16 or above, the ANE compiler rejects the operator outright and falls back to the CPU.

---

## Weight and Activation Memory Bandwidth

In real neural networks, many operators are limited not by arithmetic throughput, but by how fast data can be moved. The M6 retains a 128-bit memory bus while upgrading to LPDDR5X-10667, raising theoretical memory bandwidth from the M4's 120 GB/s to **170.5 GB/s**. Inside the ANE, weights and activations travel over two physically separate DMA paths whose bandwidth capabilities differ by nearly a factor of four.

### Weight Read Bandwidth and Hardware Decompression

Neural network weights are read-only. Inside the ANE, weights stream directly from DRAM into each compute core's 64 KiB local weight buffer via a dedicated **Kernel DMA**, **bypassing the on-chip L2 cache** and, on Core ML's default path, **not allocating in the chip's 16 MiB system-level cache (SLC)**.

We measured the ceiling of this weight path using two large-weight workloads: a 2048-channel 1×1 convolution chain (8.39 MB of weights per layer) and an LLM-sized `2560 → 9216 → 2560` MLP (94–377 MB total weights). After stripping out host wakeup overhead via firmware timestamps, the M6 sustains a weight read bandwidth of **~150 GB/s** (145–159 GB/s across experiments)—reaching nearly 90% of the chip's 170.5 GB/s theoretical limit and more than 2.2× the M4's ~67 GB/s. Any per-layer weight block from 128 KB up to 8 MB saturates this rate.

Because a single ANE streaming weights already consumes ~90% of total system memory bandwidth, **both engines must share this ~150 GB/s ceiling** when running concurrently. That is why on models with independent per-layer weights that must stream from DRAM, dual-engine speedup drops from 1.92× (when weights stay on chip) down to **~1.4×**. Even worse, if the compiler partitions a weight-bound layer by spatial rows so that both engines independently read a full copy of the weights from DRAM (as happens on a 16×32 `1×9` convolution), both engines run at 100% utilization while delivering the exact same throughput as a single engine (**1.0× speedup**). Similarly, when the ANE and GPU stream from memory simultaneously, combined bandwidth reaches 163–168 GB/s (96–99% of theoretical peak), with the ANE dropping to **~78 GB/s** and the GPU taking **85–90 GB/s**—roughly splitting the memory bus in half.

Because LLM decoding is heavily bound by this 150 GB/s weight-streaming ceiling, compressing weight volume is the most direct way to speed up inference. In Geekerwan's M6 review, they noted that when attempting to run an LLM on the ANE, their toolchain only supported INT8 weights, making it slower than 4-bit MLX on the GPU. In fact, that is a limitation of specific high-level conversion scripts rather than the hardware: at the hardware level, the M6 ANE natively supports **21 weight storage formats** (up from 13 on the M4), including INT8 (W8), **int4 block quantization**, **2-bit / 3-bit / 4-bit / 6-bit scalar palettization (LUT quantization)**, **2D / 4D vector palettization**, and combined sparse-plus-LUT compression. Compiled weights remain compressed in DRAM and are streamed by Kernel DMA according to their compressed byte size, decompressing on the fly in hardware:

![Per-layer latency vs. compressed weight bytes on weight-streaming layers](../../figs/en/light/fig7-2_weight_bytes.png)

As the left panel shows, on a weight-bound 2048-channel 1×1 convolution layer, measured latency across all compression formats tracks the M6's 150 GB/s and the M4's 67 GB/s bandwidth lines almost linearly. Relative to FP16 (52.8 µs per layer), switching to W8 cuts latency to **0.58×** (30.8 µs); switching to 4-bit palettization or int4 block quantization cuts latency to **0.30–0.32×** (16.8 µs, more than a 3× speedup); and 2-bit palettization or 90% pruning reduces latency to **0.16×** (8.4 µs).

To deploy 4-bit weights on the ANE without falling back to the CPU, however, one strict compiler rule must be respected: the scaling or vector grouping axis for int4 block quantization and vector palettization must be configured along the **output channel** axis (or per-tensor). If grouped along the input channel axis—as many generic quantization tools do by default—Core ML will still export the model file, but the underlying ANE compiler will reject the operator and silently fall back to the CPU, increasing per-layer latency to 66 µs (slower than unquantized FP16 on the ANE).

### Activation Read/Write Bandwidth and On-Chip L2

Unlike read-only weights, activation tensors must be both read and written, traveling between DRAM and the on-chip L2 cache via **Tile DMA**. To avoid hits in the 16 MiB system-level cache (SLC), we measured element-wise operators such as `x × 1.5` (1 read, 1 write) and `a + b` (2 reads, 1 write) using large 18 MB to 32 MB FP16 tensors across both engines.

The results show that **each ANE engine's combined activation read+write bandwidth to DRAM is only 35–40 GB/s** (70–80 GB/s across both engines)—roughly one-quarter of the weight read bandwidth, bottlenecked by the Tile DMA datapath itself. Moreover, a single hardware task can read at most 2 input tensors and write 1 output tensor from DRAM; when reading two inputs (`a + b`), both inputs time-share a single DMA engine rather than doubling bandwidth, making execution 1.6–2.1× slower than a single-input operator. Operators with three or more inputs or multiple outputs must be split across multiple tasks, dropping effective bandwidth at 32 MB down to 14–27 GB/s.

With activation DRAM bandwidth capped at 35–40 GB/s per engine, why aren't standard deep convolutional networks crippled by activation movement? The key is that each ANE engine contains an **on-chip L2 scratchpad** managed by the compiler at **2 MiB** capacity (64 banks, 16-byte interleaved). As long as intermediate activations between layers fit inside this 2 MiB L2, they never touch DRAM; on an L2-resident element-wise chain, a single engine sustains an internal L2 read/write bandwidth of **~243 GB/s**. When intermediate feature maps exceed 2 MiB (such as a 16 MB high-resolution feature map), the compiler slices the spatial dimension into tiles smaller than 2 MiB and runs each tile depth-first through the entire fused convolution chain—reading from DRAM only at the first layer and writing back only at the final layer. Conversely, whenever an operation breaks L2 residency—such as the separate quantize/dequantize tasks inserted in W8A8 1×1 convolutions, or unfused KV-cache movement in LLMs—performance immediately runs into the 35–40 GB/s Tile DMA ceiling.

---

## Real-World Application Performance

With the compute and bandwidth boundaries established, we benchmarked three real-world application categories—large language model inference, image classification, and optical character recognition (OCR)—across two identically configured 16 GB Mac minis (M6 vs. M4) running the exact same model binaries.

### Local Large Language Model Inference (Qwen3.5-4B)

As Geekerwan noted in their M6 review, memory capacity and a 128-bit bus make a 27B dense model impractical on a base M6 Mac mini. For 3B to 4B edge models, however, pairing the ANE's 150 GB/s weight streaming with native 4-bit and 6-bit palettized weights delivers responsive generation at a fraction of GPU power.

We first tested a standard community-converted **Qwen3.5-4B** model. It uses mixed 4-bit and 6-bit palettization, reading **~2.56 GB** of weights per generated token, and is partitioned into 8 chunks plus the LM head (9 ANE dispatches per token). During 4096-token context prefill (processed in batches of 128 tokens), the M6 reaches **1044.0 tokens/s**, or **1.83×** the M4's 569.5 tokens/s. During autoregressive decoding (with in-graph argmax), the M6 reaches **34.72 tokens/s**, or **1.86×** the M4's 18.63 tokens/s.

![ANE busy ratio and memory read bandwidth during Qwen3.5-4B execution](../../figs/en/light/fig14-1_busy_bandwidth.png)

The telemetry traces in the left column above reveal an important detail: during standard decoding, the M4's ANE utilization fluctuates wildly between 35% and 93% (averaging 76%), spending nearly a quarter of its time waiting for the host to dispatch the next chunk, whereas the M6 stays steady at 85%. Yet multiplying 2.56 GB per token by the M6's 34.72 tokens/s yields an effective weight read rate of **~89 GB/s**—only about **60%** of the M6's 150 GB/s hardware ceiling. Even though the M6 ANE is busy 85% of the time during decoding, it is not streaming weights at full bus bandwidth throughout; a significant fraction of time is spent on KV-cache activation reads and writes, the output projection head, and the host overhead of making 9 dispatches per token.

To address those bottlenecks, we tested an M6-tailored configuration: merging the 8 chunks into 4 (cutting dispatches from 9 to 5 per token), unifying weights at 4-bit quantization, and adding Multi-Token Prediction (MTP speculative decoding, verifying 3 draft tokens per step). Merging chunks and switching to 4-bit weights pushes M6 prefill to **1164.5 tokens/s** (**2.05×** M4) and raises standard decoding (without MTP) by **31%** from 34.72 to **45.64 tokens/s** (**2.02×** M4), lifting ANE utilization to 89% and memory read bandwidth above 95 GB/s (right column above). Enabling MTP speculative decoding yields an average of 1.76 accepted tokens per step on Chinese prompts, bringing M6 generation speed to **60.24 tokens/s**—approaching the 68 tokens/s Geekerwan measured on the GPU with a 35B-A3B sparse MoE model, while the M6 ANE itself draws just **1.85–2.65 W** during decoding and achieves a system net energy efficiency of **5.32 tokens/J** (**2.3×** more efficient than the on-die GPU).

### Vision and OCR Workloads

Beyond LLMs, we tested image classification (ResNet-50 at batch size 1 and batch size 16), EasyOCR text detection (CRAFT on 736×1280 full images), and EasyOCR text recognition (CRNN+LSTM at batch size 16). The chart below summarizes the M6-over-M4 speedup across all workloads:

![M6 ÷ M4 speedup across real-world workloads on the ANE](../../figs/en/light/fig14-2_speedup.png)

The two vertical dashed lines mark the 1.1× single-engine clock ratio and the 2.2× dual-engine theoretical peak ratio. Real-world speedups fall into three distinct tiers:

The top tier comprises **EasyOCR text detection (CRAFT)** and **batched ResNet-50 (batch size 16)**. In text detection, all 63 operators execute on the ANE at over 90% utilization, jumping from 22.7 images/s on the M4 to **61.0 images/s** on the M6 (**2.69×**); batch-16 ResNet-50 climbs from 606.4 to **1412.2 images/s** (**2.33×**). Both exceed the 2.2× dual-engine peak ratio thanks to large spatial feature maps that fully engage dual-engine partitioning, higher weight bandwidth that reduces tiling re-read penalties on the M4, and hardware Winograd acceleration across their 3×3 convolution layers. In wall-plug energy efficiency, the M6 ANE reaches 3.32 images/J on text detection and 82.0 images/J on batch-16 ResNet-50—**4.3×** and **2.1×** more efficient than the on-die GPU.

The middle tier comprises standard LLM prefill and decoding (**1.83–1.86×**, rising to 2.02–2.05× on the 4-chunk build), governed jointly by weight read bandwidth and per-token dispatch overhead.

The third tier comprises **single-image ResNet-50 (batch size 1)** and **EasyOCR text recognition**, which achieve only **1.42×** (830 vs. 585.6 images/s) and **1.41×** (251.2 vs. 177.8 lines/s) speedups on the M6. These two workloads illustrate the two classic boundary bottlenecks covered earlier: on batch-1 ResNet-50, total per-call runtime on the M6 is just ~1.2 ms, so the ~0.34–0.37 ms fixed host dispatch overhead consumes nearly a third of the total time and dilutes the hardware speedup; in text recognition, two bidirectional LSTM layers cannot run on the ANE and fall back to the CPU, leaving the ANE busy only 13–21% of the time and bounding overall speedup by the CPU segments.

---

Part 1 has mapped out the M6 ANE's external performance envelope: 42.3 TFLOPS (FP16) and 84.5 TOPS (INT8) direct-convolution peaks across dual engines, hardware Winograd and unstructured zero-skipping, a ~150 GB/s multi-format compressed weight stream paired with a 35–40 GB/s activation DMA path, and strong energy efficiency advantages across vision and edge LLM workloads.

In Part 2, we open up the hardware black box to examine the ANE's internal microarchitecture: its dual-engine organization, instructionless Task Descriptor (TD) frontend, NE MAC array geometry and Q15.16 fixed-point accumulator, 2 MiB on-chip L2 tiling rules, and the compiler cost model behind dual-engine partitioning.

---

*Full technical report, experimental tools, and raw data: <https://github.com/751K/Apple-Neural-Engine-Microarchitecture-Study-M6>*
