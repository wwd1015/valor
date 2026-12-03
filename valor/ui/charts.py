"""Plotly charts in the Ledger palette."""

from __future__ import annotations

import plotly.graph_objects as go

INK, INK2, LINE = "#1b2633", "#5b6776", "rgba(20,40,70,0.12)"
GREEN, BRASS, TEAL = "#004977", "#b08a2e", "#1a7bbf"
ACCENT = BRASS
FONT = dict(family="Hanken Grotesk, system-ui, sans-serif", size=12, color=INK)


def _layout(fig: go.Figure, height: int) -> go.Figure:
    fig.update_layout(height=height, margin=dict(l=10, r=20, t=10, b=30), paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="rgba(0,0,0,0)", font=FONT, showlegend=False, hovermode="closest")
    fig.update_xaxes(gridcolor=LINE, zeroline=False, tickfont=dict(family="Hanken Grotesk, sans-serif", size=11, color=INK2))
    fig.update_yaxes(gridcolor="rgba(0,0,0,0)", tickfont=dict(size=12, color=INK), automargin=True)
    return fig


def football_field(methods: list[dict], conclusion: dict) -> go.Figure:
    """Ranges by method plus the reconciled range; first-line value and exposure as reference lines."""
    rows = [(m["label"], m["low"], m["mid"], m["high"], "#8aa3b8") for m in methods]
    rows.append(("Reconciled", conclusion["low"], conclusion["mid"], conclusion["high"], GREEN))
    rows = rows[::-1]
    fig = go.Figure()
    for label, lo, mid, hi, color in rows:
        fig.add_trace(go.Bar(y=[label], x=[hi - lo], base=[lo], orientation="h", marker=dict(color=color, opacity=0.95, cornerradius=3),
                             width=0.42, hovertemplate=f"{label}<br>low {lo:,.1f} · mid {mid:,.1f} · high {hi:,.1f}<extra></extra>"))
        fig.add_trace(go.Scatter(y=[label], x=[mid], mode="markers", marker=dict(symbol="line-ns", size=20, line=dict(width=2.5, color="#ffffff")),
                                 hoverinfo="skip"))
        fig.add_annotation(y=label, x=hi, text=f"{lo:,.0f} – {hi:,.0f}", showarrow=False, xanchor="left", xshift=8,
                           font=dict(family="Hanken Grotesk, sans-serif", size=11, color=INK2))
    refs = []
    if conclusion.get("first_line_value"):
        refs.append((conclusion["first_line_value"], "First line", ACCENT, "dash"))
    if conclusion["measure"] == "enterprise_value" and conclusion.get("bank_exposure"):
        refs.append((conclusion.get("debt_ahead", 0) + conclusion["bank_exposure"], "Debt through bank", INK2, "dot"))
    elif conclusion.get("bank_exposure"):
        refs.append((conclusion["bank_exposure"], "Bank exposure", INK2, "dot"))
    for x, name, color, dash in refs:
        fig.add_vline(x=x, line=dict(color=color, width=1.5, dash=dash))
        fig.add_annotation(x=x, y=1.02, yref="paper", text=f"{name} {x:,.0f}", showarrow=False, xanchor="center", yanchor="bottom",
                           font=dict(size=11, color=color))
    _layout(fig, 70 + 52 * len(rows))
    fig.update_layout(margin=dict(l=10, r=90, t=30, b=30), barmode="overlay")
    return fig


def waterfall_chart(method: dict) -> go.Figure:
    """Recovered vs claim amount by class, low and high scenario."""
    wf = method["details"]["waterfall"]
    claims = wf["low"]["claims"]
    labels = [f"P{c['priority']} {c['claim_class']}" + (" ◆" if c["bank_share"] > 0 else "") for c in claims][::-1]
    amt = [c["amount"] for c in claims][::-1]
    lo = [c["recovered"] for c in wf["low"]["claims"]][::-1]
    hi = [c["recovered"] for c in wf["high"]["claims"]][::-1]
    fig = go.Figure()
    fig.add_trace(go.Bar(y=labels, x=amt, orientation="h", marker=dict(color="rgba(0,0,0,0)", line=dict(color=INK2, width=1)),
                         width=0.7, hovertemplate="claim %{x:,.1f}<extra></extra>"))
    fig.add_trace(go.Bar(y=labels, x=hi, orientation="h", marker=dict(color="#a9c3d9"), width=0.7,
                         hovertemplate="recovered, high %{x:,.1f}<extra></extra>"))
    fig.add_trace(go.Bar(y=labels, x=lo, orientation="h", marker=dict(color=GREEN), width=0.36,
                         hovertemplate="recovered, low %{x:,.1f}<extra></extra>"))
    _layout(fig, 60 + 44 * len(labels))
    fig.update_layout(barmode="overlay")
    return fig
