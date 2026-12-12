import { PackageGifts } from '@/components/package-gifts';
import { privateMetadata } from '@/lib/seo';

export const metadata = privateMetadata('/gifts');

export default function Page() {
  return <PackageGifts />;
}
