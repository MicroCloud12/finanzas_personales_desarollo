/* WebMCP: registra las herramientas públicas de Prisma Vault (planes, contacto y navegación) cuando el
   navegador expone navigator.modelContext o document.modelContext. Los datos (planes en MXN, correo de
   soporte y URLs públicas) los deja base.html en el bloque JSON #webmcp-data; aquí no hay plantillas. */
(function () {
  var datos = {};
  var bloque = document.getElementById("webmcp-data");
  if (bloque) {
    try {
      datos = JSON.parse(bloque.textContent) || {};
    } catch (err) {
      datos = {};
    }
  }
  var plansData = Array.isArray(datos.plans) ? datos.plans : [];
  var contactInfo = {
    organization: datos.organization || "Prisma Vault",
    email: datos.email || "",
    mailto: "mailto:" + (datos.email || ""),
    urls: datos.urls || {}
  };

  function registerPrismaWebMCP() {
    if (window.__prismaWebMcpRegistered) return;
    var contexts = [];
    if (typeof navigator !== "undefined" && navigator.modelContext && typeof navigator.modelContext.registerTool === "function") {
      contexts.push(navigator.modelContext);
    }
    if (typeof document !== "undefined" && document.modelContext && document.modelContext !== (typeof navigator !== "undefined" ? navigator.modelContext : null) && typeof document.modelContext.registerTool === "function") {
      contexts.push(document.modelContext);
    }
    if (!contexts.length) return;
    window.__prismaWebMcpRegistered = true;

    var tools = [
      {
        name: "get_pricing_plans",
        description: "Obtiene los planes de suscripción de Prisma Vault en pesos mexicanos (MXN), documentos con IA incluidos al mes y soporte de facturación CFDI.",
        inputSchema: {
          type: "object",
          properties: {
            plan: {
              type: "string",
              enum: ["gratis", "personal", "pro"],
              description: "Filtro opcional por plan (gratis, personal o pro)."
            }
          }
        },
        execute: async function (args) {
          var filtro = args && args.plan ? String(args.plan).toLowerCase() : null;
          var filtered = filtro ? plansData.filter(function (p) { return p.id === filtro; }) : plansData;
          return {
            content: [{ type: "text", text: JSON.stringify({ currency: "MXN", plans: filtered }) }]
          };
        }
      },
      {
        name: "get_contact_details",
        description: "Devuelve el correo oficial de soporte y los enlaces principales de Prisma Vault (Acerca de, Contacto, Registro, Privacidad y Términos).",
        inputSchema: {
          type: "object",
          properties: {}
        },
        execute: async function () {
          return {
            content: [{ type: "text", text: JSON.stringify(contactInfo) }]
          };
        }
      },
      {
        name: "navigate_public_page",
        description: "Navega a una sección pública de Prisma Vault (home, about, contact, register, login, privacy, terms).",
        inputSchema: {
          type: "object",
          properties: {
            page: {
              type: "string",
              enum: ["home", "about", "contact", "register", "login", "privacy", "terms"],
              description: "Página pública de destino."
            }
          },
          required: ["page"]
        },
        execute: async function (args) {
          var key = args && args.page ? args.page : "home";
          var target = contactInfo.urls[key] || contactInfo.urls.home || "/";
          window.location.assign(target);
          return {
            content: [{ type: "text", text: JSON.stringify({ navigatedTo: target }) }]
          };
        }
      }
    ];

    contexts.forEach(function (ctx) {
      tools.forEach(function (tool) {
        try {
          ctx.registerTool(tool);
        } catch (err) {}
      });
    });
  }

  window.registerPrismaWebMCP = registerPrismaWebMCP;
  registerPrismaWebMCP();
  document.addEventListener("DOMContentLoaded", registerPrismaWebMCP);
})();
