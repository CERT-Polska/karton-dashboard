let dom = document.getElementById("graph-container");
let myChart = echarts.init(dom);
let allNodes;
let isLabelsHidden = false;

const sideMenu = document.querySelector(".side-menu");
const nameEl = sideMenu.querySelector(".name");
const versionEl = sideMenu.querySelector(".version");
const aboutEl = sideMenu.querySelector(".about");

function quickElement(tagName, properties){
  const element = document.createElement(tagName);

  // since we cannot set the property directly we need to handle it this way
  if(properties.hasOwnProperty("classList")){
    for(const item of properties["classList"]){
      element.classList.add(item);
    }
    delete properties["classList"];
  }

  Object.assign(element, properties);
  return element;
}

const attr = {
  version: "0",
  info: "1",
};

const loadingOpts = {
  text: 'loading graph, please wait'
};

const arrayToObject = (array) =>
  array.reduce((obj, item) => {
    obj[item.id] = item;
    return obj;
  }, {});

window.onresize = function() {
  myChart.resize();
};

function slideMenu(left) {
  sideMenu.style.left = left + "px";
}

myChart.showLoading('default', loadingOpts);
fetch(dom.getAttribute('data-generate-url'))
  .then((res) => res.text())
  .then((raw_graph) => {
    myChart.hideLoading();
    myChart.resize();

    let graph = echarts.dataTool.gexf.parse(raw_graph);
    allNodes = arrayToObject(graph.nodes);

    option = {
      title: {
        top: "bottom",
        left: "right",
      },
      feature: {
        magicType: {
          type: ["line", "bar", "stack", "tiled"],
        },
      },
      tooltip: {
        renderMode: "richText",
        formatter: function (params) {
          if (params.dataType === "node") {
            return params.data.id;
          }
          if (params.dataType === "edge") {
            return (
              allNodes[params.data.source].name +
              " → " +
              allNodes[params.data.target].name
            );
          }
        },
      },
      legend: [],
      animation: true,
      animationDuration: 1500,
      scaleLimit: {},
      animationEasingUpdate: "quinticInOut",
      dataZoom: [
        {
          type: "inside",
        },
        {
          type: "inside",
        },
      ],
      xAxis: {
        show: false,
        scale: true,
        silent: true,
        type: "value",
      },
      yAxis: {
        show: false,
        scale: true,
        silent: true,
        type: "value",
      },

      series: [
        {
          name: "Karton map",
          type: "graph",
          layout: "force",
          force: {
            initLayout: "circular",
            edgeLength: 1700,
            repulsion: 150000,
            gravity: 0.2,
          },
          zoom: 0.1,
          edgeSymbol: ["circle", "arrow"],
          edgeSymbolSize: [4, 9],
          data: graph.nodes,
          links: graph.links,
          roam: true,
          draggable: true,
          itemStyle: {
            normal: {
              borderColor: "#fff",
              borderWidth: 1,
              shadowBlur: 10,
              shadowColor: "rgba(0, 0, 0, 0.3)",
            },
          },
          labelLayout: {
            hideOverlap: true
          },
          label: {
            position: "outside",
            show: true,
            formatter: "{b}",
          },
          lineStyle: {
            color: "source",
            curveness: 0.05,
            width: 2,
          },
          emphasis: {
            lineStyle: {
              width: 4,
            },
            focus: 'adjacency',
          },
        },
      ],
    };

    myChart.setOption(option);
  });

myChart.on("dataZoom", function (params) {
  if (
    myChart.getOption().series[0].zoom <= 0.1 &&
    myChart.getOption().series[0].zoom != 1 &&
    !isLabelsHidden
  ) {
    myChart.setOption({
      series: [
        {
          label: {
            show: false,
          },
          force: {
            friction: 0.1,
          },
        },
      ],
    });
    isLabelsHidden = true;
  } else if (
    myChart.getOption().series[0].zoom > 0.1 &&
    myChart.getOption().series[0].zoom != 1 &&
    isLabelsHidden
  ) {
    myChart.setOption({
      series: [
        {
          label: {
            show: true,
          },
          force: {
            friction: 0.1,
          },
        },
      ],
    });
    isLabelsHidden = false;
  }
});

myChart.on(
  "click",
  {
    dataType: "node",
  },
  (params) => {
    if (params.dataType === "node") {
      showInformation(params.data, params.color);
    }
    params.event.stop();
  }
);

const hoverDelay = 150;
let hoverTimer;
let highlightedItem;

function clearHover() {
  clearTimeout(hoverTimer);
  if (highlightedItem) {
    myChart.dispatchAction({ type: "downplay", ...highlightedItem });
    highlightedItem = null;
  }
}

myChart.on("mouseover", ({ seriesIndex, dataType, dataIndex }) => {
  clearHover();
  if (dataType !== "node" && dataType !== "edge") {
    return;
  }

  const item = { seriesIndex, dataType, dataIndex };
  // Undo ECharts' automatic adjacency focus before the next frame.
  myChart.dispatchAction({ type: "downplay", ...item });
  hoverTimer = setTimeout(() => {
    highlightedItem = item;
    myChart.dispatchAction({ type: "highlight", ...item });
  }, hoverDelay);
});

myChart.on("mouseout", clearHover);
myChart.on("globalout", clearHover);

myChart.on("mousemove", (params) => {
  if (params.dataType === "node") {
    myChart.getZr().setCursorStyle("pointer");
  } else {
    myChart.getZr().setCursorStyle("default");
  }
});

dom.addEventListener("click", () => {
  slideMenu(-300);
  clearWindow();
});

function showInformation(node, color) {
  clearWindow();

  nameEl.replaceChildren(
    quickElement("b", { textContent: "Name: " }),
    node.name
  );

  if (node.hasOwnProperty("attributes") && node.attributes != null) {
    if (
      attr.version in node.attributes &&
      node.attributes[attr.version] != "none"
    ) {
      versionEl.replaceChildren(
        quickElement("b", { textContent: "Version: " }),
        node.attributes[attr.version],
        quickElement("br", {})
      );
    }

    if (attr.info in node.attributes && node.attributes[attr.info] != "none") {
      const about = DOMPurify.sanitize(
        marked.parse(node.attributes[attr.info].replace(/  +/g, "")),
        { RETURN_DOM_FRAGMENT: true }
      );
      aboutEl.replaceChildren(about);
    }
  }

  slideMenu(0);
}

function clearWindow() {
  nameEl.replaceChildren();
  versionEl.replaceChildren();
  aboutEl.replaceChildren();
}
