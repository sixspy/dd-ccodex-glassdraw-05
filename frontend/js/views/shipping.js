(function (global) {
  const { defineComponent, ref, onMounted, h } = Vue;

  function wallRefCell(l) {
    const ref = l.wall_ref;
    if (!ref) return "—";
    if (ref.status === "measured" && ref.usable_mm != null) {
      return ref.usable_mm + " mm 实测";
    }
    if (ref.status === "blocked_estimate") {
      const detail = (ref.flagged || [])
        .map(function (f) {
          return f.sample_tube_no + " " + f.measured_mm + "mm";
        })
        .join("、");
      return "拦截：" + detail + "（空读估算，不得放行）";
    }
    if (ref.status === "pending") return "待测（尚无有效实测毫米）";
    return "—";
  }

  const ShippingView = defineComponent({
    name: "ShippingView",
    setup() {
      const lots = ref([]);
      const stress = ref(70);
      const outCount = ref(48);
      const selectedId = ref(1);
      const err = ref("");
      const ok = ref("");

      async function load() {
        const res = await GlassApi.shipping.lots();
        lots.value = res.items || [];
      }

      async function doStress() {
        err.value = "";
        try {
          await GlassApi.shipping.stress(selectedId.value, stress.value);
          ok.value = "应力快测已登记";
          await load();
        } catch (e) {
          err.value = e.message;
        }
      }

      async function doStamp() {
        err.value = "";
        try {
          await GlassApi.shipping.stamp(selectedId.value, stress.value);
          ok.value = "出窑合格章已盖";
          await load();
        } catch (e) {
          err.value = e.message;
          await load();
        }
      }

      async function alignOut() {
        err.value = "";
        try {
          await GlassApi.shipping.outCount(selectedId.value, outCount.value);
          ok.value = "出窑支数已对齐";
          await load();
        } catch (e) {
          err.value = e.message;
        }
      }

      onMounted(load);

      return function render() {
        const blockedLots = lots.value.filter(function (l) {
          return l.wall_ref && l.wall_ref.status === "blocked_estimate";
        });
        return h("div", {}, [
          h("h2", { class: "page-title" }, "出窑合格"),
          err.value ? h("div", { class: "alert error" }, err.value) : null,
          ok.value ? h("div", { class: "alert ok" }, ok.value) : null,
          blockedLots.length
            ? h(
                "div",
                { class: "alert error" },
                "壁厚闸口拦截：批次 " +
                  blockedLots.map(function (l) { return l.lot_code; }).join("、") +
                  " 的窑位存在测厚仪空读却带估算毫米（如 G-05 的 1.2mm）；" +
                  "页面标注待测不够，库里的假毫米必须经测厚联检事务拒绝/隔离后，出窑才能放行。"
              )
            : null,
          h("div", { class: "card" }, [
            h("h3", {}, "合格章与应力联检"),
            h("label", {}, "批次 ID"),
            h("input", {
              type: "number",
              value: selectedId.value,
              onInput: function (e) {
                selectedId.value = Number(e.target.value);
              },
            }),
            h("label", {}, "应力 MPa"),
            h("input", {
              type: "number",
              value: stress.value,
              onInput: function (e) {
                stress.value = Number(e.target.value);
              },
            }),
            h("label", {}, "出窑支数"),
            h("input", {
              type: "number",
              value: outCount.value,
              onInput: function (e) {
                outCount.value = Number(e.target.value);
              },
            }),
            h("div", { class: "toolbar" }, [
              h("button", { class: "secondary", onClick: doStress }, "登记应力"),
              h("button", { onClick: alignOut }, "对齐支数"),
              h("button", { onClick: doStamp }, "盖合格章"),
            ]),
          ]),
          h("div", { class: "card" }, [
            h(
              "table",
              { class: "data" },
              h("thead", {}, [
                h("tr", {}, [
                  h("th", {}, "批次"),
                  h("th", {}, "入窑"),
                  h("th", {}, "出窑"),
                  h("th", {}, "应力"),
                  h("th", {}, "合格章"),
                  h("th", {}, "壁厚引用（测厚毫米）"),
                  h("th", {}, "状态"),
                ]),
              ]),
              h(
                "tbody",
                {},
                lots.value.map(function (l) {
                  return h("tr", { key: l.id }, [
                    h("td", {}, l.lot_code),
                    h("td", {}, l.in_tube_count),
                    h("td", {}, l.out_tube_count != null ? l.out_tube_count : "—"),
                    h("td", {}, l.stress_checked ? "已检" : "未检"),
                    h("td", {}, l.stamp_applied ? "已盖" : "未盖"),
                    h("td", { class: "wall-ref-cell" }, wallRefCell(l)),
                    h("td", {}, l.ship_status),
                  ]);
                })
              )
            ),
          ]),
        ]);
      };
    },
  });

  global.GlassShippingView = ShippingView;
})(window);
