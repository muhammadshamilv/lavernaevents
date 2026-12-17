import { useEffect, useState, type ChangeEvent } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { isAxiosError } from "axios";
import { Camera, CheckCircle2, KeyRound, ShieldCheck, Trash2, UserRound } from "lucide-react";
import { Card, FormError } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { PasswordInput } from "@/components/ui/password-input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Modal, ModalActions } from "@/components/ui/modal";
import { IconChip, PageHeader } from "@/components/portal/PortalUI";
import {
  changePasswordSchema,
  profileSchema,
  type ChangePasswordFormValues,
  type ProfileFormValues,
} from "@/schemas/auth.schema";
import {
  useChangePasswordMutation,
  useDeleteAccountMutation,
  useUpdateProfileMutation,
} from "@/queries/useAuthQueries";
import { useMySubscription } from "@/queries/useMembershipQueries";
import { useAuthStore } from "@/stores/auth.store";
import { getApiErrorMessage, getApiFieldErrors } from "@/lib/apiError";

const MAX_IMAGE_MB = 5;

function SuccessNote({ message }: { message: string }) {
  return (
    <div role="status" className="flex items-center gap-2 rounded-2xl bg-emerald-50 px-4 py-3 text-sm font-medium text-emerald-700 ring-1 ring-emerald-100">
      <CheckCircle2 className="h-4 w-4 shrink-0" />
      {message}
    </div>
  );
}

function ProfileCard() {
  const { user } = useAuthStore();
  const mutation = useUpdateProfileMutation();
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState("");
  const [fileError, setFileError] = useState("");
  const [saved, setSaved] = useState(false);

  const {
    register,
    handleSubmit,
    setError,
    formState: { errors },
  } = useForm<ProfileFormValues>({
    resolver: zodResolver(profileSchema),
    defaultValues: { full_name: user?.full_name ?? "" },
  });

  useEffect(() => {
    if (!file) {
      setPreview("");
      return;
    }
    const url = URL.createObjectURL(file);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);

  const onPickFile = (event: ChangeEvent<HTMLInputElement>) => {
    const picked = event.target.files?.[0];
    setFileError("");
    setSaved(false);

    if (!picked) return;

    if (!["image/jpeg", "image/png"].includes(picked.type)) {
      setFileError("Only JPG and PNG images are allowed.");
      return;
    }
    if (picked.size > MAX_IMAGE_MB * 1024 * 1024) {
      setFileError(`Image must be ${MAX_IMAGE_MB} MB or smaller.`);
      return;
    }
    setFile(picked);
  };

  const onSubmit = (values: ProfileFormValues) => {
    setSaved(false);
    mutation.mutate(
      { full_name: values.full_name, profile_image: file ?? undefined },
      {
        onSuccess: () => {
          setFile(null);
          setSaved(true);
        },
        onError: (error) => {
          const fieldErrors = getApiFieldErrors(error);
          if (fieldErrors.full_name) setError("full_name", { message: fieldErrors.full_name });
          if (fieldErrors.profile_image) setFileError(fieldErrors.profile_image);
        },
      }
    );
  };

  const avatar = preview || user?.profile_image || "";

  return (
    <Card className="p-5 sm:p-6">
      <div className="flex items-center gap-3">
        <IconChip icon={UserRound} accent="pink" />
        <div className="min-w-0">
          <h2 className="text-lg font-bold text-[var(--brand-navy)]">Profile</h2>
          <p className="text-sm text-slate-500">Your name and photo.</p>
        </div>
      </div>

      <form className="mt-6 space-y-5" onSubmit={handleSubmit(onSubmit)} noValidate>
        <div className="flex items-center gap-4">
          <div className="flex h-20 w-20 shrink-0 items-center justify-center overflow-hidden rounded-full bg-slate-100 text-slate-400 ring-4 ring-white shadow-lg shadow-[var(--brand-navy)]/10">
            {avatar ? (
              <img src={avatar} alt="Profile" className="h-full w-full object-cover" />
            ) : (
              <UserRound className="h-9 w-9" />
            )}
          </div>

          <div className="min-w-0">
            <label
              htmlFor="profile_image"
              className="inline-flex min-h-10 cursor-pointer items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-semibold text-[var(--brand-navy)] transition-all active:scale-95 hover:border-[var(--brand-pink)]/40 hover:bg-slate-50 focus-within:ring-2"
            >
              <Camera className="h-4 w-4" />
              Change photo
            </label>
            <input
              id="profile_image"
              type="file"
              accept="image/png,image/jpeg"
              className="sr-only"
              onChange={onPickFile}
            />
            <p className="mt-1.5 text-xs text-slate-500">JPG or PNG, up to {MAX_IMAGE_MB} MB.</p>
            <FormError message={fileError} />
          </div>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="full_name">Full name</Label>
          <Input
            id="full_name"
            autoComplete="name"
            hasError={!!errors.full_name}
            {...register("full_name")}
          />
          <FormError message={errors.full_name?.message} />
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className="min-w-0 space-y-1.5">
            <Label>Mobile number</Label>
            <p className="truncate rounded-2xl border border-slate-100 bg-slate-50 px-4 py-2.5 text-sm text-slate-600">
              {user?.mobile_number}
            </p>
          </div>
          <div className="min-w-0 space-y-1.5">
            <Label>Email</Label>
            <p className="truncate rounded-2xl border border-slate-100 bg-slate-50 px-4 py-2.5 text-sm text-slate-600">
              {user?.email}
            </p>
          </div>
        </div>

        {mutation.isError && (
          <FormError
            message={getApiErrorMessage(mutation.error, "Could not update your profile.")}
          />
        )}
        {saved && <SuccessNote message="Profile updated." />}

        <Button type="submit" className="w-full sm:w-auto" isLoading={mutation.isPending}>
          Save changes
        </Button>
      </form>
    </Card>
  );
}

function PasswordCard() {
  const mutation = useChangePasswordMutation();
  const [saved, setSaved] = useState(false);

  const {
    register,
    handleSubmit,
    reset,
    setError,
    formState: { errors },
  } = useForm<ChangePasswordFormValues>({
    resolver: zodResolver(changePasswordSchema),
  });

  const onSubmit = (values: ChangePasswordFormValues) => {
    setSaved(false);
    mutation.mutate(values, {
      onSuccess: () => {
        reset();
        setSaved(true);
      },
      onError: (error) => {
        const fieldErrors = getApiFieldErrors(error);
        for (const field of [
          "current_password",
          "new_password",
          "new_password_confirm",
        ] as const) {
          if (fieldErrors[field]) setError(field, { message: fieldErrors[field] });
        }
      },
    });
  };

  return (
    <Card className="p-5 sm:p-6">
      <div className="flex items-center gap-3">
        <IconChip icon={KeyRound} accent="navy" />
        <div className="min-w-0">
          <h2 className="text-lg font-bold text-[var(--brand-navy)]">Change password</h2>
          <p className="text-sm text-slate-500">
            You'll stay signed in here; other devices will be signed out.
          </p>
        </div>
      </div>

      <form className="mt-6 space-y-5" onSubmit={handleSubmit(onSubmit)} noValidate>
        <div className="space-y-1.5">
          <Label htmlFor="current_password">Current password</Label>
          <PasswordInput
            id="current_password"
            autoComplete="current-password"
            placeholder="••••••••"
            hasError={!!errors.current_password}
            {...register("current_password")}
          />
          <FormError message={errors.current_password?.message} />
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="new_password">New password</Label>
          <PasswordInput
            id="new_password"
            autoComplete="new-password"
            placeholder="••••••••"
            hasError={!!errors.new_password}
            {...register("new_password")}
          />
          <FormError message={errors.new_password?.message} />
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="new_password_confirm">Confirm new password</Label>
          <PasswordInput
            id="new_password_confirm"
            autoComplete="new-password"
            placeholder="••••••••"
            hasError={!!errors.new_password_confirm}
            {...register("new_password_confirm")}
          />
          <FormError message={errors.new_password_confirm?.message} />
        </div>

        {mutation.isError && (
          <FormError
            message={getApiErrorMessage(mutation.error, "Could not change the password.")}
          />
        )}
        {saved && <SuccessNote message="Password changed." />}

        <Button type="submit" className="w-full sm:w-auto" isLoading={mutation.isPending}>
          Update password
        </Button>
      </form>
    </Card>
  );
}

function DeleteAccountCard() {
  const mutation = useDeleteAccountMutation();
  const subscription = useMySubscription();
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [understood, setUnderstood] = useState(false);
  const [paidNotice, setPaidNotice] = useState("");
  const [paidAck, setPaidAck] = useState(false);

  // The server is the judge of "active paid plan" (it answers 409 with the
  // plan details); the plan we already know about lets us warn up front.
  const plan = subscription.data;
  const knownPaid =
    !!plan && plan.status === "ACTIVE" && Number(plan.plan.price) > 0 && new Date(plan.expires_at) > new Date();
  const paidWarning =
    paidNotice ||
    (knownPaid
      ? `${plan.plan.name} is active until ${new Date(plan.expires_at).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}. Deleting your account ends it and no refund is made.`
      : "");

  const close = () => {
    if (mutation.isPending) return;
    setOpen(false);
    setPassword("");
    setUnderstood(false);
    setPaidNotice("");
    setPaidAck(false);
    mutation.reset();
  };

  const canSubmit = password.length > 0 && understood && (!paidWarning || paidAck);

  const submit = () => {
    if (!canSubmit) return;

    mutation.mutate(
      {
        password,
        confirm: true,
        ...(paidWarning && paidAck ? { acknowledge_paid_subscription: true as const } : {}),
      },
      {
        onError: (error) => {
          if (isAxiosError(error) && error.response?.status === 409) {
            const text = getApiFieldErrors(error).paid_subscription;
            if (text) {
              setPaidNotice(text);
              setPaidAck(false);
            }
          }
        },
      },
    );
  };

  return (
    <Card className="p-5 sm:p-6 lg:col-span-2">
      <div className="flex items-center gap-3">
        <IconChip icon={Trash2} accent="navy" />
        <div className="min-w-0">
          <h2 className="text-lg font-bold text-[var(--brand-navy)]">Delete my account</h2>
          <p className="text-sm text-slate-500">
            Erase your personal details and everything you created. This cannot be undone.
          </p>
        </div>
      </div>

      <Button type="button" variant="outline" className="mt-5 w-full sm:w-auto" onClick={() => setOpen(true)}>
        Delete my account…
      </Button>

      <Modal
        open={open}
        onClose={close}
        busy={mutation.isPending}
        tone="danger"
        icon={Trash2}
        title="Delete your account?"
        description="Please read this before you continue."
        footer={
          <ModalActions>
            <Button variant="outline" onClick={close} disabled={mutation.isPending} data-autofocus>
              Keep my account
            </Button>
            <Button onClick={submit} isLoading={mutation.isPending} disabled={!canSubmit}>
              Delete my account
            </Button>
          </ModalActions>
        }
      >
        <div className="space-y-4 text-sm text-slate-600">
          <div>
            <p className="font-semibold text-[var(--brand-navy)]">What will be deleted</p>
            <ul className="mt-1 list-disc space-y-0.5 pl-5">
              <li>Your name, email, mobile number and profile photo.</li>
              <li>All your events, guest lists, invitations, photos and videos.</li>
              <li>Your custom templates and notifications. You will be signed out everywhere.</li>
            </ul>
          </div>
          <div>
            <p className="font-semibold text-[var(--brand-navy)]">What we must keep</p>
            <p className="mt-1">
              Payment and invoice records are kept, without your personal details, because the law and our accounting
              require it.
            </p>
          </div>

          {paidWarning && (
            <div role="alert" className="rounded-2xl bg-amber-50 px-4 py-3 text-amber-800 ring-1 ring-amber-200">
              <p className="font-semibold">You have a paid plan</p>
              <p className="mt-1">{paidWarning}</p>
              <label className="mt-3 flex cursor-pointer items-start gap-2.5">
                <input
                  type="checkbox"
                  checked={paidAck}
                  onChange={(event) => setPaidAck(event.target.checked)}
                  className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--brand-pink)]"
                />
                <span>I understand my paid plan ends now and I will not be refunded.</span>
              </label>
            </div>
          )}

          <div className="space-y-1.5">
            <Label htmlFor="delete_password">Your password</Label>
            <PasswordInput
              id="delete_password"
              autoComplete="current-password"
              placeholder="••••••••"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </div>

          <label className="flex cursor-pointer items-start gap-2.5">
            <input
              type="checkbox"
              checked={understood}
              onChange={(event) => setUnderstood(event.target.checked)}
              className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--brand-pink)]"
            />
            <span>I understand this permanently deletes my account and cannot be undone.</span>
          </label>

          {mutation.isError && !paidNotice && (
            <FormError message={getApiErrorMessage(mutation.error, "Could not delete the account.")} />
          )}
        </div>
      </Modal>
    </Card>
  );
}

export default function AccountSettings() {
  const { user } = useAuthStore();

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-6 lg:px-8 lg:py-10">
      <PageHeader
        eyebrow="Account"
        icon={ShieldCheck}
        title="Account settings"
        description="Manage your profile and sign-in details."
      />

      <div className="mt-6 grid gap-6 lg:grid-cols-2 lg:items-start">
        <ProfileCard />
        <PasswordCard />
        {user?.role !== "ADMIN" && <DeleteAccountCard />}
      </div>
    </div>
  );
}