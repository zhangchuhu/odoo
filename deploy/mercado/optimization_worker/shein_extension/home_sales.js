(function (root) {
  "use strict";

  // A sales badge belongs to the card containing it, never to the page or store.
  function cardSales(card, isVisible, mexico=false) {
    const labels = Array.from(card.querySelectorAll('.bs-product-card__sales-label'))
      .filter(isVisible)
      .map(node => (node.innerText ?? node.textContent ?? '').trim());
    const english = /^(?:\+\s*)?(?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d{1,2})?)\s*k?\s*\+?\s+sold$/i;
    const spanish = /^(?:\+\s*)?(?:\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d{1,2})?)\s*(?:k|mil)?\s*\+?\s+vendid[oa]s?$/i;
    if (!labels.length || labels.some(text => !(english.test(text) || (mexico && spanish.test(text))) ||
        (text.startsWith('+') && text.lastIndexOf('+') > 0))) return null;
    const distinct = [...new Set(labels)];
    return distinct.length === 1 ? distinct[0] : null;
  }

  function cardMetrics(card,isVisible) {
    const nodes = [...card.querySelectorAll('.bs-product-card__sp-star-text, [class*="review" i], [class*="rating" i]')].filter(isVisible);
    const labels = [...new Set(nodes.flatMap(node => [node.innerText, node.getAttribute?.('aria-label')].filter(Boolean).map(text=>text.trim())).filter(text => text && text.length<=120))];
    const one = regex => {
      const matches = labels.flatMap(text => [...text.matchAll(regex)].map(match => match[1]));
      return matches.length && new Set(matches).size===1 ? matches[0] : null;
    };
    const prices = [...new Set([...card.querySelectorAll('.bs-product-card__final-price, .normal-price-ctn__sale-price, .product-card__price, .product-card__bottom-wrapper-price')]
      .filter(isVisible).flatMap(node=>(node.innerText || '').trim().split(/\n+/)).map(value=>value.trim()).filter(value=>/^\$[\d,.]+$/.test(value)))];
    return {price_display:prices.length===1 ? prices[0] : null,reviews_display:one(/(?:^|[^\w.,])((?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)k?\+?)\s+reviews?\b/gi) || one(/^\(\s*((?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)k?\+?)\s*\)$/gi),
      rating_display:one(/\b(?:average rating|rating)\s*:?\s*([0-5](?:\.\d{1,2})?)(?![\d.])/gi),labels};
  }

  function productReviews(doc, isVisible) {
    const values = Array.from(doc.querySelectorAll('.product-intro__head-reviews-text'))
      .filter(isVisible).map(node => (node.innerText ?? node.textContent ?? '').trim());
    if (!values.length) return null;
    const parsed = values.map(text => /^\(?\s*((?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*k?\s*\+?)\s+(?:reviews?|reseñas?|comentarios?)\s*\)?$/i.exec(text)?.[1] ?? null);
    if (parsed.some(value => value === null) || new Set(parsed).size !== 1) return null;
    return parsed[0];
  }

  function productRating(doc, isVisible) {
    const values = Array.from(doc.querySelectorAll('.product-intro__head-reviews-btn'))
      .filter(isVisible).map(node => /\b(?:Average Rating|Valoración media|Calificación promedio|Puntuación media)\s*:?\s*([0-5](?:\.\d{1,2})?)\b/i.exec(node.getAttribute('aria-label') || '')?.[1] ?? null);
    if (!values.length || values.some(value => value === null || Number(value) > 5) || new Set(values).size !== 1) return null;
    return values[0];
  }

  function productPrice(doc, isVisible, mexico=false) {
    const values = Array.from(doc.querySelectorAll('#productMainPriceId')).filter(isVisible)
      .map(node => (node.innerText ?? node.textContent ?? '').trim());
    if (!values.length || new Set(values).size !== 1) return null;
    const display = mexico ? values[0].replace(/^MXN?\s*(?=\$)/i,'').replace(/\s*MXN$/i,'') : values[0];
    const match = /^\$\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2}))?$/.exec(display);
    if (!match) return null;
    return {amount: match[1].replaceAll(',', '') + '.' + (match[2] || '00'), currency: mexico ? 'MXN' : 'USD', source:'product_detail'};
  }

  function noSearchResults(doc,isVisible,query) {
    if(typeof query!=='string' || !query.trim())return false;
    const rows=Array.from(doc.querySelectorAll('.product-list-v2__hypernym-hint-old')).filter(isVisible);
    if(rows.length!==1)return false;
    const text=(rows[0].innerText ?? rows[0].textContent ?? '').trim();
    const match=/^We couldn't find any results for (.+?) but these other products might interest you:?$/i.exec(text) ||
      /^No (?:se encontraron|encontramos) resultados para ["“]?(.+?)["”]?(?:,? pero estos otros productos (?:podrían interesarte|te pueden interesar))?[:.]?$/i.exec(text);
    const norm=value=>value.trim().replace(/\s+/g,' ').toLowerCase();
    return !!match && norm(match[1])===norm(query);
  }

  const api = {cardSales, cardMetrics, productReviews, productRating, productPrice, noSearchResults};
  if (typeof module !== 'undefined') module.exports = api;
  root.SheinHomeSales = api;
})(globalThis);
