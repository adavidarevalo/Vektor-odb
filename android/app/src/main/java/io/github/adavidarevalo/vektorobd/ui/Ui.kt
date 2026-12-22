package io.github.adavidarevalo.vektorobd.ui

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.DashPathEffect
import android.graphics.Paint
import android.graphics.Path
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView

/** Colors of the desktop app and the website. */
object C {
    val BG = Color.parseColor("#0F1115")
    val CARD = Color.parseColor("#1A202C")
    val LINE = Color.parseColor("#2D3748")
    val TEXT = Color.parseColor("#E5E7EB")
    val MUTED = Color.parseColor("#9CA3AF")
    val SKY = Color.parseColor("#38BDF8")
    val GREEN = Color.parseColor("#34D399")
    val AMBER = Color.parseColor("#FBBF24")
    val RED = Color.parseColor("#F87171")
}

fun Context.dp(v: Int): Int = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v.toFloat(), resources.displayMetrics).toInt()

fun Context.text(value: CharSequence = "", size: Float = 15f, color: Int = C.TEXT, bold: Boolean = false): TextView =
    TextView(this).apply {
        text = value
        textSize = size
        setTextColor(color)
        if (bold) typeface = Typeface.DEFAULT_BOLD
        setLineSpacing(0f, 1.15f)
    }

fun Context.card(): LinearLayout = LinearLayout(this).apply {
    orientation = LinearLayout.VERTICAL
    val pad = dp(14)
    setPadding(pad, pad, pad, pad)
    background = GradientDrawable().apply { setColor(C.CARD); cornerRadius = dp(10).toFloat(); setStroke(dp(1), C.LINE) }
    layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT)
        .apply { bottomMargin = dp(12) }
}

fun Context.button(label: String, primary: Boolean = false, onClick: () -> Unit): Button = Button(this).apply {
    text = label
    isAllCaps = false
    textSize = 15f
    setTextColor(if (primary) C.BG else C.TEXT)
    background = GradientDrawable().apply {
        setColor(if (primary) C.SKY else C.CARD); cornerRadius = dp(8).toFloat()
        if (!primary) setStroke(dp(1), C.LINE)
    }
    minHeight = dp(48)
    setOnClickListener { onClick() }
    layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT)
        .apply { bottomMargin = dp(10) }
}

/** A labeled value tile (two per row). */
class Tile(context: Context) : LinearLayout(context) {
    val label = context.text(size = 12f, color = C.MUTED)
    val value = context.text(size = 22f, bold = true)

    init {
        orientation = VERTICAL
        val pad = context.dp(10)
        setPadding(pad, pad, pad, pad)
        background = GradientDrawable().apply { setColor(C.CARD); cornerRadius = context.dp(8).toFloat(); setStroke(context.dp(1), C.LINE) }
        addView(label)
        addView(value)
        gravity = Gravity.START
    }
}

/** Two series over the last N samples, with dashed guides at ±limit. */
class TrimChart(context: Context) : View(context) {
    var series: List<Pair<List<Double?>, Int>> = emptyList()
        set(v) { field = v; invalidate() }
    var capacity = 240
    var limit = 10.0

    private val axis = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = C.LINE; strokeWidth = context.dp(1).toFloat() }
    private val guide = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = C.AMBER; alpha = 140; strokeWidth = context.dp(1).toFloat(); style = Paint.Style.STROKE
        pathEffect = DashPathEffect(floatArrayOf(12f, 8f), 0f)
    }
    private val line = Paint(Paint.ANTI_ALIAS_FLAG).apply { strokeWidth = context.dp(2).toFloat(); style = Paint.Style.STROKE }
    private val label = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = C.MUTED; textSize = context.dp(10).toFloat() }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        setMeasuredDimension(MeasureSpec.getSize(widthMeasureSpec), context.dp(170))
    }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        val all = series.flatMap { it.first }.filterNotNull()
        // Range: the guides always fit; the data widens it with a 15 % margin.
        val top = maxOf(limit, all.maxOrNull() ?: 0.0)
        val bottom = minOf(-limit, all.minOrNull() ?: 0.0)
        val pad = (top - bottom) * 0.15
        val hi = top + pad
        val lo = bottom - pad
        fun y(v: Double) = (h * (hi - v) / (hi - lo)).toFloat()
        canvas.drawLine(0f, y(0.0), w, y(0.0), axis)
        for (g in listOf(limit, -limit)) {
            val path = Path().apply { moveTo(0f, y(g)); lineTo(w, y(g)) }
            canvas.drawPath(path, guide)
            val tag = "%+.0f %%".format(g)
            canvas.drawText(tag, w - label.measureText(tag) - 4f, y(g) + (if (g > 0) label.textSize + 2f else -4f), label)
        }
        for ((points, color) in series) {
            line.color = color
            val path = Path()
            var started = false
            points.forEachIndexed { i, v ->
                val x = w * (capacity - points.size + i) / (capacity - 1).coerceAtLeast(1)
                if (v == null) { started = false; return@forEachIndexed }
                if (!started) path.moveTo(x, y(v)) else path.lineTo(x, y(v))
                started = true
            }
            canvas.drawPath(path, line)
        }
    }
}
