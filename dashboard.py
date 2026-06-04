import streamlit as st
import requests
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from datetime import datetime

# --------------------------------------------------
# CONFIG
# --------------------------------------------------

API_URL = "http://localhost:8000"
STORE_ID = "STORE_BLR_002"

st.set_page_config(
    page_title="Store Intelligence Dashboard",
    page_icon="🏪",
    layout="wide"
)

# --------------------------------------------------
# HELPERS
# --------------------------------------------------

@st.cache_data(ttl=5)
def get_metrics():
    return requests.get(
        f"{API_URL}/stores/{STORE_ID}/metrics"
    ).json()

@st.cache_data(ttl=5)
def get_funnel():
    return requests.get(
        f"{API_URL}/stores/{STORE_ID}/funnel"
    ).json()

@st.cache_data(ttl=5)
def get_anomalies():
    return requests.get(
        f"{API_URL}/stores/{STORE_ID}/anomalies"
    ).json()

@st.cache_data(ttl=5)
def get_health():
    return requests.get(
        f"{API_URL}/health"
    ).json()

# --------------------------------------------------
# LOAD DATA
# --------------------------------------------------

metrics = get_metrics()
funnel = get_funnel()
anomalies = get_anomalies()
health = get_health()

# --------------------------------------------------
# HEADER
# --------------------------------------------------

st.title("  Store Intelligence Dashboard")

st.caption(
    f"Store: {STORE_ID} | Last Refresh: {datetime.now().strftime('%H:%M:%S')}"
)

# --------------------------------------------------
# KPI CARDS
# --------------------------------------------------

c1, c2, c3, c4 = st.columns(4)

with c1:
    st.metric(
        "Unique Visitors",
        metrics["unique_visitors"]
    )

with c2:
    st.metric(
        "Conversion Rate",
        f"{metrics['conversion_rate'] * 100:.1f}%"
    )

with c3:
    st.metric(
        "Queue Depth",
        metrics["queue_depth"]
    )

with c4:
    st.metric(
        "Abandonment Rate",
        f"{metrics['abandonment_rate'] * 100:.1f}%"
    )

st.divider()

# --------------------------------------------------
# FUNNEL + HEALTH
# --------------------------------------------------

left, right = st.columns([3, 1])

with left:

    st.subheader("Conversion Funnel")

    funnel_df = pd.DataFrame(funnel["stages"])

    fig = go.Figure(
        go.Funnel(
            y=funnel_df["stage"],
            x=funnel_df["visitors"]
        )
    )

    fig.update_layout(height=450)

    st.plotly_chart(
        fig,
        use_container_width=True
    )

with right:

    st.subheader("System Health")

    status = health["status"]

    if status == "OK":
        st.success(status)

    elif status == "DEGRADED":
        st.warning(status)

    else:
        st.error(status)

    st.metric(
        "Total Events",
        health["total_events"]
    )

    if health["stores"]:
        store_health = health["stores"][0]

        st.write("Store Feed Status")

        if store_health["status"] == "OK":
            st.success("Feed Healthy")
        else:
            st.error(store_health["status"])

        st.write(
            f"Lag: {int(store_health['lag_seconds'])} sec"
        )

st.divider()

# --------------------------------------------------
# ZONE ANALYTICS
# --------------------------------------------------

st.subheader("Zone Analytics")

zones = pd.DataFrame(
    metrics["avg_dwell_per_zone"]
)

if not zones.empty:

    fig = px.bar(
        zones,
        x="zone_id",
        y="avg_dwell_ms",
        text="visit_count",
        title="Average Dwell Time by Zone"
    )

    st.plotly_chart(
        fig,
        use_container_width=True
    )

    st.dataframe(
        zones,
        use_container_width=True
    )

else:
    st.info("No zone data available")

st.divider()

# --------------------------------------------------
# ANOMALIES
# --------------------------------------------------

st.subheader("Anomalies")

if len(anomalies["anomalies"]) == 0:

    st.success(
        "No active anomalies detected"
    )

else:

    for anomaly in anomalies["anomalies"]:

        st.error(
            f"{anomaly['type']} | "
            f"Severity: {anomaly['severity']}"
        )

st.divider()

# --------------------------------------------------
# RAW API DATA
# --------------------------------------------------

with st.expander("Metrics API Response"):
    st.json(metrics)

with st.expander("Funnel API Response"):
    st.json(funnel)

with st.expander("Health API Response"):
    st.json(health)

with st.expander("Anomaly API Response"):
    st.json(anomalies)