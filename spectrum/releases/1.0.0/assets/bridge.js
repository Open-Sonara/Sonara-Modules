/* Talks to Sonara through the custom component bridge (MODULES.md, "The bridge").
   A classic script: it defines window.SonaraComponent.connect(handlers). */
(function () {
  "use strict";

  function connect(handlers) {
    var next = 1;
    var pending = {};
    window.addEventListener("message", function (event) {
      if (event.source !== window.parent) return;
      var message = event.data;
      if (!message || message.sonara !== 1 || typeof message.type !== "string") return;
      if (message.type === "response") {
        var waiting = pending[message.id];
        if (!waiting) return;
        delete pending[message.id];
        clearTimeout(waiting.timer);
        if (message.ok) waiting.resolve(message.result);
        else waiting.reject(new Error((message.error && message.error.message) || "Refused"));
        return;
      }
      var handler = handlers && handlers[message.type];
      if (typeof handler === "function") handler(message);
    });

    function request(method, params) {
      return new Promise(function (resolve, reject) {
        var id = next++;
        pending[id] = {
          resolve: resolve,
          reject: reject,
          timer: setTimeout(function () {
            delete pending[id];
            reject(new Error("Sonara didn't answer"));
          }, 10000),
        };
        window.parent.postMessage({ sonara: 1, type: "request", id: id, method: method, params: params || {} }, "*");
      });
    }

    window.parent.postMessage({ sonara: 1, type: "ready" }, "*");
    return {
      request: request,
      resize: function (height) {
        window.parent.postMessage({ sonara: 1, type: "resize", height: height }, "*");
      },
    };
  }

  window.SonaraComponent = { connect: connect };
})();
