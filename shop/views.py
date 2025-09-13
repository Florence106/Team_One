import logging
import stripe
import json
from decimal import Decimal, InvalidOperation
from django.shortcuts import render, get_object_or_404, HttpResponse, redirect
from django.core.paginator import Paginator
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.utils import timezone
from datetime import timedelta
from django.contrib.auth import get_user_model, authenticate
from django.views.decorators.http import require_POST

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
import jwt


from .models import (
    Cart,
    CartItem,
    Product,
    EnvironmentalMetric,
    Subscription,
)
from .jwt_utils import generate_subscription_jwt, generate_api_jwt

# Stripe config
stripe.api_key = getattr(settings, "STRIPE_SECRET_KEY", "")

User = get_user_model()

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def protected_view(request):
    return Response({"message": f"Hello {request.user.username}, you are authenticated!"})

@require_GET
@csrf_exempt
def protected_view(request):
    """
    Example protected endpoint that requires a valid JWT.
    """
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        return JsonResponse({"error": "Missing or invalid Authorization header"}, status=401)

    token = auth_header.split(" ")[1]
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=["HS256"])
        return JsonResponse({"message": f"Hello, {payload.get('email', 'user')}!"}, status=200)
    except jwt.ExpiredSignatureError:
        return JsonResponse({"error": "Token has expired"}, status=401)
    except jwt.InvalidTokenError:
        return JsonResponse({"error": "Invalid token"}, status=401)
# ------------------------------
# Simple JSON auth endpoints (for tests & API clients)
# ------------------------------
@api_view(["POST"])
def signup(request):
    """
    POST /signup/  { username, email, password }
    Creates a user and returns a JWT (generated with jwt_utils.generate_api_jwt).
    """
    data = request.data
    username = data.get("username")
    email = data.get("email")
    password = data.get("password")

    if not username or not password:
        return Response({"error": "username and password required"}, status=400)

    if User.objects.filter(username=username).exists():
        return Response({"error": "username already exists"}, status=400)

    user = User.objects.create_user(username=username, email=email or "", password=password)
    token = generate_api_jwt(user)
    return Response({"access_token": token}, status=201)


@api_view(["POST"])
def login(request):
    """
    POST /login/  { username, password }
    Authenticates and returns a JWT (same generator).
    """
    data = request.data
    username = data.get("username")
    password = data.get("password")

    user = authenticate(request, username=username, password=password)
    if user is None:
        # try authenticate by email (if allowed)
        try:
            u = User.objects.filter(email=username).first()
            if u:
                user = authenticate(request, username=u.username, password=password)
        except Exception:
            user = None

    if user:
        token = generate_api_jwt(user)
        return Response({"access_token": token}, status=200)

    return Response({"error": "Invalid credentials"}, status=401)


@api_view(["GET"])
def protected_view(request):
    """
    A simple protected endpoint used in tests.
    The test will call this endpoint via DRF's APIClient with the Authorization header.
    We protect it by requiring DRF's authentication/permission system (set in pytest/test config).
    """
    # If this view is hit, DRF's authentication has already populated request.user.
    username = request.user.username if hasattr(request, "user") and request.user else "anonymous"
    return Response({"message": f"Access granted for {username}"})


# ------------------------------
# Product views (unchanged)
# ------------------------------

def product_list(request):
    qs = Product.objects.all().order_by("-created_at")
    paginator = Paginator(qs, getattr(settings, "PRODUCTS_PER_PAGE", 12))
    page_number = request.GET.get("page")
    page = paginator.get_page(page_number)
    return render(request, "shop/product_list.html", {"page": page})


def product_detail(request, slug):
    product = get_object_or_404(Product, slug=slug)
    metrics = product.metrics.all()[:10]
    return render(request, "shop/product_detail.html", {"product": product, "metrics": metrics})


# ------------------------------
# Subscriptions & Dashboard
# (I'll preserve your previous logic; paste your current dashboard + stripe/webhook/cart code here)
# ------------------------------

def _monthly_price_for_tier(tier: str) -> Decimal:
    tier_map = getattr(settings, "SUBSCRIPTION_TIERS", {"basic": 10.0, "pro": 50.0, "research": 200.0})
    try:
        monthly = Decimal(str(tier_map.get(tier, 0.0)))
    except (InvalidOperation, TypeError):
        monthly = Decimal("0.0")
    return monthly


@login_required
def dashboard(request):
    subs = request.user.subscriptions.all()
    latest_sub = subs.order_by("-end_date").first()
    api_token = latest_sub.api_key if latest_sub and latest_sub.active else None

    cart = Cart.objects.filter(user=request.user, checked_out=False).first()
    orders = Cart.objects.filter(user=request.user, checked_out=True).prefetch_related("items__product").order_by("-created_at")

    cart_items, cart_total = [], Decimal("0.00")
    if cart:
        cart_items = cart.items.select_related("product").all()
        cart_total = sum([i.subtotal for i in cart_items]) if cart_items else Decimal("0.00")

    return render(
        request,
        "shop/dashboard.html",
        {
            "subscriptions": subs,
            "api_token": api_token,
            "STRIPE_PUBLISHABLE_KEY": settings.STRIPE_PUBLISHABLE_KEY,
            "tier_prices": getattr(settings, "SUBSCRIPTION_TIERS", {"basic": 10.0, "pro": 50.0, "research": 200.0}),
            "cart_items": cart_items,
            "cart_total": cart_total,
            "orders": orders,
        },
    )


@login_required
def create_checkout_session(request):
    if request.method != "POST":
        return HttpResponse(status=405)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except Exception:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    tier = data.get("tier", "basic")
    months = int(data.get("months", 1))
    if months <= 0:
        months = 1
    if months > 24:
        months = 24

    PRICE_MAP = getattr(settings, "STRIPE_PRICE_MAP", {})
    price_id = PRICE_MAP.get(tier)
    if not price_id:
        return JsonResponse({"error": "Invalid tier or Stripe price not configured"}, status=400)

    end_date = timezone.now() + timedelta(days=30 * months)
    monthly_price = _monthly_price_for_tier(tier)
    total_price = (monthly_price * Decimal(months)).quantize(Decimal("0.01"))

    try:
        checkout_session = stripe.checkout.Session.create(
            payment_method_types=["card"],
            mode="payment",
            line_items=[{"price": price_id, "quantity": 1}],
            success_url=request.build_absolute_uri("/stripe-success/") + "?session_id={CHECKOUT_SESSION_ID}",
            cancel_url=request.build_absolute_uri("/stripe-cancel/"),
            metadata={"user_id": str(request.user.id), "tier": tier, "months": str(months)},
        )
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)

    Subscription.objects.create(
        user=request.user,
        tier=tier,
        months=months,
        end_date=end_date,
        active=False,
        stripe_checkout_session=checkout_session.id,
        price=total_price,
    )

    return JsonResponse({"sessionId": checkout_session.id})

logger = logging.getLogger(__name__)
handler = logging.FileHandler("stripe_webhook.log")
handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logger.addHandler(handler)
logger.setLevel(logging.DEBUG)
# Only one csrf_exempt decorator required
@csrf_exempt
def stripe_webhook(request):
    """
    Robust Stripe webhook handler:
    - logs incoming events
    - supports checkout.session.completed and invoice.payment_succeeded
    - marks Subscription.active and generates api_key via generate_subscription_jwt
    - safe if STRIPE_WEBHOOK_SECRET is not configured (useful during local dev)
    """
    payload = request.body
    sig_header = request.META.get("HTTP_STRIPE_SIGNATURE", "")
    webhook_secret = getattr(settings, "STRIPE_WEBHOOK_SECRET", None)

    # log raw payload for debugging (file will be created locally)
    try:
        logger.debug("Received webhook; sig_header=%s", sig_header[:50])
        logger.debug("Raw payload: %s", payload.decode("utf-8")[:2000])
    except Exception:
        logger.exception("Failed logging payload")

    try:
        if webhook_secret:
            # verifies signature; will raise if invalid
            event = stripe.Webhook.construct_event(payload, sig_header, webhook_secret)
        else:
            # no secret in dev: just parse the JSON body (safer for local testing)
            event = json.loads(payload)
    except Exception as e:
        logger.exception("Webhook construct/parse error: %s", e)
        return HttpResponse(status=400)

    event_type = event.get("type")
    logger.info("Handling Stripe event: %s", event_type)

    # Helper to mark subscription active and create jwt
    def activate_subscription_for_checkout(checkout_id=None, metadata=None):
        # try lookup by stored stripe_checkout_session
        sub = None
        if checkout_id:
            sub = Subscription.objects.filter(stripe_checkout_session=checkout_id).first()
            logger.debug("Lookup by stripe_checkout_session=%s => %s", checkout_id, bool(sub))

        # fallback: try metadata (user_id + tier)
        if not sub and metadata:
            user_id = metadata.get("user_id")
            tier = metadata.get("tier")
            if user_id and tier:
                sub = Subscription.objects.filter(user__id=user_id, tier=tier, active=False).order_by("-start_date").first()
                logger.debug("Fallback lookup by user_id=%s,tier=%s => %s", user_id, tier, bool(sub))

        if sub:
            try:
                months = int(metadata.get("months", sub.months or 1)) if metadata else sub.months or 1
            except Exception:
                months = sub.months or 1

            sub.active = True
            sub.months = months
            sub.end_date = timezone.now() + timedelta(days=30 * months)
            monthly_price = _monthly_price_for_tier(sub.tier)
            try:
                sub.price = (monthly_price * Decimal(sub.months)).quantize(Decimal("0.01"))
            except Exception:
                sub.price = monthly_price
            # generate JWT token tied to subscription end_date
            try:
                sub.api_key = generate_subscription_jwt(sub)
            except Exception:
                logger.exception("Failed generating subscription JWT for sub id=%s", sub.id)
                sub.api_key = None
            sub.save()
            logger.info("Activated subscription id=%s user=%s tier=%s", sub.id, sub.user_id, sub.tier)
            return True
        else:
            logger.warning("No matching Subscription found for checkout_id=%s metadata=%s", checkout_id, metadata)
            return False

    # ---- handle checkout.session.completed ----
    if event_type == "checkout.session.completed":
        sess = event["data"]["object"]
        checkout_id = sess.get("id")
        metadata = sess.get("metadata", {}) or {}
        logger.debug("checkout.session.completed id=%s metadata=%s", checkout_id, metadata)

        # If metadata indicates subscription tier -> handle subscription flow
        if metadata.get("tier"):
            ok = activate_subscription_for_checkout(checkout_id=checkout_id, metadata=metadata)
            if not ok:
                # leave 200 to avoid repeated retries but log for dev
                logger.warning("checkout.session.completed: subscription not activated for checkout_id=%s", checkout_id)

        # If metadata indicates cart -> mark cart as checked out
        elif metadata.get("cart_id"):
          cart_id = metadata.get("cart_id")
          user_id = metadata.get("user_id")
          try:
            cart = Cart.objects.filter(id=cart_id, user__id=user_id, checked_out=False).first()
            if cart:
              cart.checked_out = True
              cart.stripe_session_id = checkout_id
              cart.payment_completed_at = timezone.now()
              cart.save()
              logger.info("Cart %s checked out for user %s", cart_id, user_id)
            else:
              logger.warning("Cart not found or already checked out: %s", cart_id)
          except Exception:
            logger.exception("Error processing cart checkout for cart_id=%s", cart_id)
    # ---- handle recurring invoice success (subscription recurring payment) ----
    elif event_type == "invoice.payment_succeeded":
        invoice = event["data"]["object"]
        stripe_sub_id = invoice.get("subscription")
        logger.debug("invoice.payment_succeeded subscription=%s", stripe_sub_id)
        if stripe_sub_id:
            sub = Subscription.objects.filter(stripe_subscription_id=stripe_sub_id).first()
            if sub:
                try:
                    sub.active = True
                    monthly_price = _monthly_price_for_tier(sub.tier)
                    sub.price = (monthly_price * Decimal(sub.months)).quantize(Decimal("0.01"))
                    sub.api_key = generate_subscription_jwt(sub)
                    sub.save()
                    logger.info("Recurring payment processed: sub id=%s", sub.id)
                except Exception:
                    logger.exception("Failed to update subscription for recurring invoice: sub id=%s", sub.id)
            else:
                logger.warning("No Subscription found for stripe subscription id %s", stripe_sub_id)

    else:
        logger.info("Unhandled Stripe event type: %s", event_type)

    return HttpResponse(status=200)

@login_required
def stripe_success(request):
    """
    Called after successful payment. Ensures the Subscription is activated
    and generates an API token even if webhook fails.
    """
    session_id = request.GET.get("session_id")
    if not session_id:
        return render(request, "shop/stripe_success.html", {"error": "No session ID"})

    try:
        # Retrieve session from Stripe
        checkout_session = stripe.checkout.Session.retrieve(session_id)
        metadata = checkout_session.get("metadata", {})
        tier = metadata.get("tier")
        months = int(metadata.get("months", 1))

        # Find matching subscription
        sub = Subscription.objects.filter(
            stripe_checkout_session=session_id,
            user=request.user
        ).first()

        if sub:
            sub.active = True
            sub.months = months
            sub.end_date = timezone.now() + timedelta(days=30 * months)
            monthly_price = _monthly_price_for_tier(sub.tier)
            sub.price = (monthly_price * Decimal(sub.months)).quantize(Decimal("0.01"))
            sub.api_key = generate_subscription_jwt(sub)
            sub.save()
            token = sub.api_key
        else:
            token = None

    except Exception as e:
        token = None

    return render(request, "shop/stripe_success.html", {"api_token": token})


def stripe_cancel(request):
    return render(request, "shop/stripe_cancel.html")


# ------------------------------
# Cart
# ------------------------------

@login_required
def add_to_cart(request, product_id):
    product = get_object_or_404(Product, id=product_id)
    cart, _ = Cart.objects.get_or_create(user=request.user, checked_out=False)
    item, created = CartItem.objects.get_or_create(cart=cart, product=product)
    if not created:
        item.quantity += 1
        item.save()
    return redirect("view_cart")


@login_required
def view_cart(request):
    cart = Cart.objects.filter(user=request.user, checked_out=False).first()
    items = cart.items.select_related("product").all() if cart else []
    total = sum([i.subtotal for i in items]) if items else Decimal("0.00")
    return render(request, "shop/cart.html", {"cart": cart, "items": items, "total": total})


@login_required
def remove_from_cart(request, item_id):
    CartItem.objects.filter(id=item_id, cart__user=request.user).delete()
    return redirect("view_cart")


# ------------------------------
# Dev helper
# ------------------------------

@login_required
@require_POST
def simulate_subscription(request):
    months = int(request.POST.get("months", 1)) if request.POST.get("months") else 1
    tier = request.POST.get("tier", "basic")
    if months <= 0:
        months = 1
    if months > 240:
        months = 240

    end_date = timezone.now() + timedelta(days=30 * months)
    monthly_price = _monthly_price_for_tier(tier)
    total_price = (monthly_price * Decimal(months)).quantize(Decimal("0.01"))

    sub = Subscription.objects.create(
        user=request.user,
        tier=tier,
        months=months,
        end_date=end_date,
        active=True,
        price=total_price,
    )

    sub.api_key = generate_subscription_jwt(sub)
    sub.save()

    return redirect("dashboard")


@login_required
def cancel_subscription(request, sub_id):
    sub = get_object_or_404(Subscription, id=sub_id, user=request.user)
    sub.active = False
    sub.api_key = None
    sub.save()
    return redirect("dashboard")


@login_required
def create_cart_checkout_session(request):
    """
    Create a Stripe Checkout session for all items in the user's cart.
    """
    cart = Cart.objects.filter(user=request.user, checked_out=False).first()
    if not cart or not cart.items.exists():
        return JsonResponse({"error": "Cart is empty"}, status=400)

    # Build line items from cart
    line_items = []
    currency = getattr(settings, "STRIPE_CURRENCY", "usd")
    for item in cart.items.select_related("product").all():
        unit_amount = int(item.product.price * 100)
        line_items.append({
            "price_data": {
                "currency": currency,
                "product_data": {
                    "name": item.product.name,
                },
                "unit_amount": unit_amount,  # Stripe expects cents
            },
            "quantity": item.quantity,
        })

    try:
        checkout_session = stripe.checkout.Session.create(
            payment_method_types=["card"],
            mode="payment",
            line_items=line_items,
            success_url=request.build_absolute_uri("/cart-success/") + "?session_id={CHECKOUT_SESSION_ID}",
            cancel_url=request.build_absolute_uri("/cart-cancel/"),
            metadata={"user_id": str(request.user.id), "cart_id": str(cart.id)},
        )
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)

    return JsonResponse({"sessionId": checkout_session.id})


@login_required
def cart_success(request):
    """
    Redirect users to My Orders after a successful cart payment.
    """
    return redirect("my_orders")


def cart_cancel(request):
    return render(request, "shop/cart_cancel.html")


@login_required
def my_orders(request):
    orders = Cart.objects.filter(user=request.user, checked_out=True).order_by("-created_at")
    try:
        return render(request, "shop/orders.html", {"orders": orders})
    except Exception:
        return render(request, "shop/my_orders.html", {"orders": orders})
