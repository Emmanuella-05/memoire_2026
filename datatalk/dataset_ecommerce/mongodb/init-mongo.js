// Exécuté automatiquement par l'image officielle mongo au PREMIER démarrage (volume vide).
// Charge /seed/ecommerce.json ({ collection: [documents] }) dans la base "ecommerce".
const fs = require("fs");
const data = JSON.parse(fs.readFileSync("/seed/ecommerce.json", "utf8"));
const target = db.getSiblingDB("ecommerce");

for (const [name, docs] of Object.entries(data)) {
  target[name].drop();
  for (let i = 0; i < docs.length; i += 5000) {
    target[name].insertMany(docs.slice(i, i + 5000), { ordered: false });
  }
  print(`ecommerce.${name} : ${target[name].countDocuments()} documents`);
}

target.product_reviews.createIndex({ product_id: 1 });
target.product_reviews.createIndex({ customer_id: 1 });
target.support_tickets.createIndex({ customer_id: 1 });
target.support_tickets.createIndex({ category: 1, created_at: 1 });
target.browsing_sessions.createIndex({ customer_id: 1 });
target.product_catalog.createIndex({ product_id: 1 }, { unique: true });
