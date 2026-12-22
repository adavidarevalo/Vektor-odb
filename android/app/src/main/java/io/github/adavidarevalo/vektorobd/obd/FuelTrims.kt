package io.github.adavidarevalo.vektorobd.obd

/**
 * Fuel-trim pattern from live samples: total trim (STFT + LTFT) per bank at idle and under load.
 * Same rules as _bank_trim / _classify_trims in src/analytics/derived_metrics.py.
 */
enum class TrimPattern { INSUFFICIENT_DATA, WITHIN_SPEC, VACUUM_LEAK_SUSPECTED, FUEL_DELIVERY_SUSPECTED, LEAN_OVERALL, RICH_OVERALL }

data class BankTrim(val bank: Int, val idle: Double?, val load: Double?, val idleSamples: Int, val loadSamples: Int, val average: Double?)

data class TrimSummary(val pattern: TrimPattern, val worst: BankTrim?, val banks: List<BankTrim>)

const val IDLE_RPM_MAX = 1000.0
const val LOAD_PCT_MIN = 40.0
const val LOAD_RPM_MIN = 2000.0
const val TRIM_LIMIT_PCT = 10.0
const val MIN_CONDITION_SAMPLES = 5

/** One polling cycle: PID → value (0x0C RPM, 0x0D speed, 0x04 load, 0x06..0x09 trims). */
typealias Sample = Map<Int, Double>

class FuelTrimTracker {
    private val totals = mapOf(1 to Acc(), 2 to Acc())

    private class Acc {
        val all = mutableListOf<Double>()
        val idle = mutableListOf<Double>()
        val load = mutableListOf<Double>()
    }

    fun reset() = totals.values.forEach { it.all.clear(); it.idle.clear(); it.load.clear() }

    fun add(sample: Sample) {
        val rpm = sample[0x0C]
        val speed = sample[0x0D]
        val loadPct = sample[0x04]
        val idle = rpm != null && rpm < IDLE_RPM_MAX && (speed == null || speed == 0.0)
        val loaded = !idle && ((loadPct != null && loadPct > LOAD_PCT_MIN) || (rpm != null && rpm > LOAD_RPM_MIN))
        for ((bank, stftPid, ltftPid) in listOf(Triple(1, 0x06, 0x07), Triple(2, 0x08, 0x09))) {
            val stft = sample[stftPid]
            val ltft = sample[ltftPid]
            if (stft == null && ltft == null) continue
            val total = (stft ?: 0.0) + (ltft ?: 0.0)
            val acc = totals.getValue(bank)
            acc.all += total
            if (idle) acc.idle += total else if (loaded) acc.load += total
        }
    }

    fun summary(): TrimSummary {
        val banks = totals.filterValues { it.all.isNotEmpty() }.map { (bank, a) ->
            BankTrim(bank, a.idle.averageOrNull(), a.load.averageOrNull(), a.idle.size, a.load.size, a.all.averageOrNull())
        }
        return classify(banks)
    }

    private fun List<Double>.averageOrNull(): Double? = if (isEmpty()) null else average()
}

fun classify(banks: List<BankTrim>): TrimSummary {
    val usable = banks.filter { it.idleSamples >= MIN_CONDITION_SAMPLES && it.loadSamples >= MIN_CONDITION_SAMPLES }
    if (usable.isEmpty()) {
        val avg = banks.mapNotNull { it.average }
        val pattern = if (avg.isNotEmpty() && avg.all { kotlin.math.abs(it) <= TRIM_LIMIT_PCT }) TrimPattern.WITHIN_SPEC
        else TrimPattern.INSUFFICIENT_DATA
        return TrimSummary(pattern, null, banks)
    }
    // Classified using the bank that deviates most.
    val worst = usable.maxBy { maxOf(kotlin.math.abs(it.idle ?: 0.0), kotlin.math.abs(it.load ?: 0.0)) }
    val idle = worst.idle ?: 0.0
    val load = worst.load ?: 0.0
    val pattern = when {
        kotlin.math.abs(idle) <= TRIM_LIMIT_PCT && kotlin.math.abs(load) <= TRIM_LIMIT_PCT -> TrimPattern.WITHIN_SPEC
        idle > TRIM_LIMIT_PCT && idle - load >= 5.0 -> TrimPattern.VACUUM_LEAK_SUSPECTED
        load > TRIM_LIMIT_PCT && load - idle >= 3.0 -> TrimPattern.FUEL_DELIVERY_SUSPECTED
        idle > TRIM_LIMIT_PCT || load > TRIM_LIMIT_PCT -> TrimPattern.LEAN_OVERALL
        else -> TrimPattern.RICH_OVERALL
    }
    return TrimSummary(pattern, worst, banks)
}
